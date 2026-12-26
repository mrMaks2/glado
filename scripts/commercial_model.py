"""Recalculate solo-owner economics. All prices/quotas come from accounts.plans.

No invoice or customer measurement is implied. Taxes are a replaceable scenario,
not an assignment of the owner's tax regime. CSV is the editable spreadsheet
equivalent; optional XLSX contains input cells and formulas for unit economics.
"""
import argparse
import csv
import json
from decimal import Decimal as D, ROUND_CEILING
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from accounts.plans import CATALOG_VERSION, PLAN_DEFINITIONS


def dec(value):
    return D(str(value))


def units(inputs, plan, profile, scenario, vat_rate=D(0)):
    config = PLAN_DEFINITIONS[plan]
    load = dec(inputs['usage_profiles'][profile])
    stress = inputs['scenarios'][scenario]
    gross = dec(config['amount']) * (1-dec(inputs['discount_rate']))
    collected = gross * (1-dec(stress['refund_rate']))
    revenue = collected / (1 + vat_rate)
    vat = collected - revenue
    fees = gross * dec(inputs['acquiring_rate'])
    tax = revenue * dec(inputs['revenue_tax_rate'])
    attempts = dec(config['limits']['parser_runs']) * load
    # Attempts include unsuccessful work and retries. A retry is another unit,
    # never a multiplier on top of a fully consumed finite allowance.
    gb = attempts * dec(inputs['proxy_mb_per_attempt']) * dec(stress['traffic_multiplier']) / 1000
    estimated_proxy = gb * dec(inputs['proxy_rub_per_gb']) * dec(stress['proxy_multiplier'])
    reserved_proxy = attempts * dec(inputs['parser_budget_reserve_rub_per_attempt'])
    parser = max(reserved_proxy, estimated_proxy)
    other = dec(inputs['per_customer_other_cost_rub'][plan]) * dec(stress['fixed_multiplier'])
    contribution = revenue - fees - tax - parser - other
    hours = dec(inputs['support_minutes_per_customer']) * dec(stress['support_multiplier']) / 60
    return dict(gross=gross, collected=collected, revenue=revenue, vat=vat, acquiring=fees, tax=tax,
                attempts=attempts, successful_results=attempts*dec(stress['success_rate']),
                proxy_gb=gb, estimated_proxy=estimated_proxy, parser_reserve=reserved_proxy,
                parser_cost=parser, other_cost=other, contribution=contribution,
                margin=contribution/gross, support_hours=hours,
                browser_hours=attempts*dec(inputs['browser_seconds_per_attempt'])/3600,
                provider_cap_must_be_verified=True)


def scenario(inputs, customers, profile, stress_name, plan_mix=None, vat_rate=D(0)):
    stress = inputs['scenarios'][stress_name]
    mix = plan_mix or inputs['plan_mix']
    data = {plan: units(inputs, plan, profile, stress_name, vat_rate) for plan in mix}
    total = lambda key: sum(dec(customers)*dec(weight)*data[plan][key] for plan, weight in mix.items())
    fixed = sum(dec(value) for value in inputs['fixed_costs_rub'].values())
    fixed += sum(dec(step['monthly_rub']) for step in inputs['infrastructure_steps'] if customers > step['after_customers'])
    fixed *= dec(stress['fixed_multiplier'])
    # Trial is a real budget even with zero paying customers.
    trial_parser = dec(inputs['free_trials_per_month']) * dec(PLAN_DEFINITIONS['trial']['limits']['parser_runs']) * dec(inputs['parser_budget_reserve_rub_per_attempt'])
    replacement_cac = dec(customers)*dec(inputs['monthly_churn_rate'])*dec(inputs['acquisition_cost_per_customer'])
    annual_revenue = total('revenue') * 12
    additional_insurance = min(dec(inputs['ip_additional_insurance_cap_rub']),
        max(D(0), annual_revenue-dec(inputs['ip_additional_insurance_threshold_rub']))*dec(inputs['ip_additional_insurance_rate']))
    insurance = (dec(inputs['ip_fixed_insurance_annual_rub'])+additional_insurance)/12
    # Sole proprietor, no employees: eligible contributions reduce USN up to
    # the whole tax. Monthly values are reserves, not the statutory due dates.
    usn_after_reduction = max(D(0), total('tax')-insurance)
    tax_and_insurance = insurance + usn_after_reduction
    extra_insurance_reserve = max(D(0), insurance-total('tax'))
    cash = total('contribution') - fixed - trial_parser - replacement_cac - extra_insurance_reserve
    weeks_per_month = dec(52)/12
    support_capacity = dec(inputs['owner_support_weekly_hours'])*weeks_per_month*dec(inputs['owner_work_weeks_per_year'])/52
    return {'customers': customers, 'profile': profile, 'scenario': stress_name,
            'revenue': total('revenue'), 'variable_contribution': total('contribution'),
            'fixed_and_steps': fixed, 'free_trials': trial_parser, 'replacement_cac': replacement_cac,
            'cash_result': cash, 'owner_available_income': max(D(0), cash),
            'business_deficit': max(D(0), -cash), 'insurance_reserve': insurance,
            'usn_after_reduction': usn_after_reduction, 'usn_and_insurance': tax_and_insurance,
            'vat_reserve': total('vat'), 'vat_rate': vat_rate,
            'vat_eligibility_review': total('collected')*12 > dec(inputs['vat_review_threshold_rub']),
            'parser_attempts': total('attempts'), 'browser_hours': total('browser_hours'),
            'support_hours': total('support_hours'), 'support_capacity_hours': support_capacity,
            'solo_capacity_exceeded': total('support_hours') > support_capacity}


def write_csv(path, rows):
    with path.open('w', encoding='utf-8-sig', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        for row in rows:
            writer.writerow({key: str(value.quantize(D('0.01'))) if isinstance(value, D) else value for key, value in row.items()})


def launch_scenarios(inputs):
    """What remains for unquoted costs. A shared parser pool is never charged twice."""
    from copy import deepcopy
    rows = []
    for mode in ("disabled", "storefront", "search", "both"):
        for stress in inputs["scenarios"]:
            for profile in ("normal", "p95_hypothesis", "maximum"):
                params = deepcopy(inputs)
                if mode == "disabled":
                    params["parser_budget_reserve_rub_per_attempt"] = 0
                    params["proxy_rub_per_gb"] = 0
                trial_count = dec(params["free_trials_per_month"])
                trial_minutes = trial_count * dec(params.get("support_minutes_per_trial", 0))
                support = units(params, "beginner", profile, stress)["support_hours"]
                capacity = scenario(params,0,profile,stress)["support_capacity_hours"]
                ceiling = int(max(D(0),capacity - trial_minutes/60) / support)
                for n in sorted({0,5,25,100,ceiling}):
                    base = scenario(params,n,profile,stress)
                    cash = base["cash_result"]
                    for rate in map(dec,params.get("unquoted_cost_per_account_rub",[0])):
                        result = cash - (n+trial_count)*rate
                        rows.append(dict(mode=mode, stress=stress, profile=profile, paying=n, trials=trial_count,
                            support_ceiling=ceiling, support_minutes=base["support_hours"]*60+trial_minutes,
                            support_exceeded=n>ceiling, shared_attempts=base["parser_attempts"] if mode!="disabled" else 0,
                            extra_per_account=rate, result=result, residual=max(D(0),result),
                            max_extra_per_account=max(D(0),cash)/(n+trial_count) if n+trial_count else 0,
                            required_extra_per_payer=max(D(0),-cash)/n if n else 0))
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--inputs', type=Path, default=ROOT/'docs/commercial/model-inputs.json')
    parser.add_argument('--output', type=Path, default=ROOT/'docs/commercial/model-output')
    args = parser.parse_args()
    inputs = json.loads(args.inputs.read_text(encoding='utf-8'))
    if sum(dec(x) for x in inputs['plan_mix'].values()) != 1:
        raise SystemExit('Plan mix must sum to 1')
    for key in ('revenue_tax_rate', 'acquiring_rate', 'discount_rate', 'refund_rate', 'monthly_churn_rate'):
        if not 0 <= dec(inputs[key]) < 1:
            raise SystemExit(f'Invalid fraction: {key}')
    args.output.mkdir(parents=True, exist_ok=True)
    write_csv(args.output/'launch-sensitivity.csv', launch_scenarios(inputs))
    counts = (0, 1, 5, 10, 25, 50, 100, 300, 1000)
    rows = [scenario(inputs, n, p, s) for s in inputs['scenarios'] for p in inputs['usage_profiles'] for n in counts]
    write_csv(args.output/'business-scenarios.csv', rows)
    write_csv(args.output/'business-by-plan.csv', [
        {'plan': plan, **scenario(inputs, n, p, s, {plan: 1})}
        for plan in inputs['plan_mix'] for s in inputs['scenarios'] for p in inputs['usage_profiles'] for n in counts])
    write_csv(args.output/'vat-sensitivity.csv', [
        {'vat_scenario': name, **scenario(inputs, n, 'maximum', s, vat_rate=dec(rate))}
        for name, rate in inputs['vat_scenarios'].items() for s in inputs['scenarios'] for n in counts])
    unit_rows = [{'plan': plan, 'profile': p, 'scenario': s, **units(inputs, plan, p, s)} for plan in inputs['plan_mix'] for p in inputs['usage_profiles'] for s in inputs['scenarios']]
    write_csv(args.output/'plan-unit-economics.csv', unit_rows)
    # Enumerate nonlinear infrastructure steps rather than using a misleading
    # single fixed-cost / average-contribution fraction.
    breakeven = {}
    for stress in inputs['scenarios']:
        for profile in inputs['usage_profiles']:
            values = [scenario(inputs, n, profile, stress) for n in range(0, 3001)]
            first = lambda field: next((row['customers'] for row in values if row[field] >= 0), None)
            breakeven[f'{stress}/{profile}'] = {'cash': first('cash_result'),
                'solo_max_customers': int(values[0]['support_capacity_hours'] / units(inputs, 'beginner', profile, stress)['support_hours'])}
    cashflow, paid = [], D(0)
    balance = dec(inputs['initial_cash_rub']) - dec(inputs['one_off_transition_rub'])
    cumulative = -dec(inputs['one_off_transition_rub'])
    for index, acquisition in enumerate(inputs['new_customers_per_month']):
        new = dec(acquisition)*dec(inputs['seasonality'][index])
        paid = paid*(1-dec(inputs['monthly_churn_rate'])) + new
        row = scenario(inputs, paid, 'maximum', 'base')
        # Replace steady-state churn CAC with actual acquisition cash this month.
        flow = row['cash_result'] + row['replacement_cac'] - new*dec(inputs['acquisition_cost_per_customer'])
        cumulative += flow
        balance += flow
        cashflow.append({'month': index+1, 'paying': paid, 'new': new, 'cash_flow': flow,
                         'balance': balance, 'cumulative_after_transition': cumulative,
                         'owner_available_income': max(D(0), flow)})
    write_csv(args.output/'cashflow.csv', cashflow)
    summary = {'catalog_version': CATALOG_VERSION, 'as_of': inputs['as_of'],
        'status': 'CONDITIONAL_MODEL_NOT_RELEASE_APPROVAL', 'unknowns': inputs['unknowns'],
        'breakeven': breakeven,
        'minimum_client_contribution': str(min(row['contribution'] for row in unit_rows)),
        'max_cash_gap_before_initial_funding': str(max(D(0), -min(row['cumulative_after_transition'] for row in cashflow))),
        'first_month_positive_cashflow': next((r['month'] for r in cashflow if r['cash_flow'] >= 0), None),
        'minimum_balance': str(min(r['balance'] for r in cashflow)),
        'annual_prepayment': 'Not offered; 30-day recognized revenue only',
        'p95': 'Hypothesis, not a measured percentile',
        'wb_api_fee': 'Unknown, excluded explicitly; add confirmed invoice before launch'}
    summary['owner_compensation']='User instruction: no imputed wage or assumed personal contributions; income is the cash residual after business expenses'
    summary['tax_model']=f"Confirmed IP USN income; 6% standard rate scenario, no employees, {inputs['tax_year']} insurance. Verify regional rate, VAT and all IP activities. Monthly reserves are not a tax return."
    (args.output/'summary.json').write_text(json.dumps(summary, ensure_ascii=False, indent=2)+'\n', encoding='utf-8')
    lines = ['# Расчёт экономики', '', 'Все суммы — допущения, не счета. Неизвестная плата WB API исключена и блокирует окончательный вывод.', '',
             '| Клиенты | Выручка | Денежный результат | Доступный доход владельца | Часы поддержки |', '| ---: | ---: | ---: | ---: | ---: |']
    for row in rows:
        if row['scenario'] == 'base' and row['profile'] == 'maximum':
            lines.append('| ' + ' | '.join(str(row[key].quantize(D('0.01'))) if isinstance(row[key], D) else str(row[key]) for key in ('customers', 'revenue', 'cash_result', 'owner_available_income', 'support_hours')) + ' |')
    lines += ['', f"Безубыточность (база, все лимиты): {breakeven['base/maximum']}.",
              f"Пиковый кассовый разрыв: {summary['max_cash_gap_before_initial_funding']} ₽.",
              f"Минимальный вклад клиента по сценариям: {summary['minimum_client_contribution']} ₽.",
              'По указанию владельца условная зарплата и личные вложения не вычитаются. Отрицательный остаток — дефицит бизнеса, а не отрицательная зарплата.',
              f"Учтён резерв обязательных взносов ИП за {inputs['tax_year']} год и их уменьшение УСН без двойного вычитания. НДС/региональная ставка/прочие доходы ИП требуют уточнения; варианты НДС 0% и 5% даны отдельно.",
              '1000 клиентов — расчёт стоимости, не подтверждение мощности или возможности обслуживания одним владельцем.']
    (args.output/'RESULTS.md').write_text('\n'.join(lines)+'\n', encoding='utf-8')
    try:
        from openpyxl import Workbook
    except ImportError:
        print('CSV spreadsheet equivalent generated; install openpyxl only if XLSX is needed')
    else:
        book = Workbook()
        sheet = book.active
        sheet.title = 'Unit economics'
        sheet.append(['Plan', 'Price', 'Discount', 'Refund', 'Fee', 'Tax', 'Parser attempts', 'Reserve RUB', 'Other RUB', 'Net revenue', 'Contribution'])
        for index, plan in enumerate(inputs['plan_mix'], start=2):
            definition = PLAN_DEFINITIONS[plan]
            sheet.append([plan, definition['amount'], inputs['discount_rate'], inputs['refund_rate'], inputs['acquiring_rate'], inputs['revenue_tax_rate'], definition['limits']['parser_runs'], inputs['parser_budget_reserve_rub_per_attempt'], inputs['per_customer_other_cost_rub'][plan],
                          f'=B{index}*(1-C{index})*(1-D{index})', f'=J{index}-B{index}*(1-C{index})*E{index}-J{index}*F{index}-G{index}*H{index}-I{index}'])
        sheet.freeze_panes='A2'
        for title, data in [('Business scenarios', rows), ('Cashflow', cashflow)]:
            tab=book.create_sheet(title)
            tab.append(list(data[0]))
            for row in data:
                tab.append([float(v) if isinstance(v,D) else v for v in row.values()])
            tab.freeze_panes='A2'
        book.create_sheet('Assumptions')['A1']='NOT INVOICES. Edit model-inputs.json, rerun script. WB API fee unresolved. CSV/JSON are authoritative. Unit economics cells are editable formulas; scenario tabs are recalculated by Python.'
        book.save(args.output/'financial-model.xlsx')
    print(json.dumps({key:summary[key] for key in ('minimum_client_contribution','max_cash_gap_before_initial_funding','first_month_positive_cashflow')},ensure_ascii=False))


if __name__ == '__main__':
    main()
