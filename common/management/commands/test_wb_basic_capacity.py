import json

from django.core.management.base import BaseCommand

from common.wb_capacity import BasicCapacityScenario, simulate_basic_capacity


class Command(BaseCommand):
    help = "Model whether the current GlaDO request schedule fits WB Basic Token limits."

    def add_arguments(self, parser):
        parser.add_argument("--samples", type=int, default=20_000)
        parser.add_argument("--json", action="store_true", dest="as_json")

    def handle(self, *args, **options):
        samples = max(int(options["samples"]), 100)
        regular = simulate_basic_capacity(BasicCapacityScenario(samples=samples))
        concentrated = simulate_basic_capacity(
            BasicCapacityScenario(
                tokens_sharing_seller_limit=5,
                samples=samples,
                seed=739_2027,
            )
        )
        payload = {
            "regular_distinct_sellers": regular,
            "stress_five_tokens_one_seller": concentrated,
        }
        if options["as_json"]:
            self.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2))
            return

        self.stdout.write("WB Basic Token capacity test")
        for label, result in payload.items():
            utilization = result["maximum_utilization"]
            stress = result["bounded_retry_stress"]
            self.stdout.write(
                (
                    f"- {label}: critical={result['critical_probability']:.4%}; "
                    f"low_headroom={result['low_headroom_probability']:.4%}; "
                    f"p95={utilization['p95']:.2%}; p99={utilization['p99']:.2%}; "
                    f"bottleneck={result['most_common_bottleneck']}"
                )
            )
            self.stdout.write(
                (
                    "  all-automations/all-retries stress: "
                    f"{stress['requests']}/{stress['capacity']} "
                    f"({stress['utilization']:.2%}), critical={stress['critical']}"
                )
            )
