"""Rich, explicitly labelled teaching data in a disposable database only."""

import json
import math
import os
from datetime import timedelta
from decimal import Decimal
from pathlib import Path


def main():
    import django
    django.setup()
    from django.conf import settings
    from django.utils import timezone
    from accounts.models import User, UserProfile
    from api_tokens.models import UserWBToken
    from catalog.models import CabinetProduct, ProductSnapshot
    from statistics_app.models import Statics
    from unit_economics.models import ProductCost
    from unit_economics.financial_reports import import_report
    from leftovers.models import Supplier
    from leftovers.procurement import save_order
    from feedback_tools.models import AutoReplyRule
    from search_tools.models import SeoTrackingRule, SeoTrackingSnapshot
    from workspaces.models import AuditEvent, AutomationPolicy, AutomationRun, Membership, Notification, WorkspaceTask
    from support_chat.models import SupportConversation, SupportMessage
    from ab_tests.models import ABTest, ABTestVariant, ABTestInterval
    from wb_simulator.server import StateStore

    root = Path(__file__).resolve().parent.parent
    directory = Path(os.environ["VIDEO_GUIDE_RUN_DIR"]).resolve()
    if settings.SETTINGS_MODULE != "wb_simulator.settings" or not directory.is_relative_to((root / ".video-guide").resolve()):
        raise RuntimeError("Refusing to seed outside the isolated video sandbox")
    today, now = timezone.localdate(), timezone.now()
    state = StateStore(directory / "simulator.sqlite3").value
    user = User.objects.get(username="wb-sim")
    user.first_name, user.last_name = "Анна", "Миронова"
    user.save()
    tokens = list(UserWBToken.objects.filter(user=user).order_by("id"))
    for index, token in enumerate(tokens):
        token.token_name = "VERA · Основной кабинет" if index == 0 else "VERA · Вторая витрина"
        token.initial_sync_completed_at = now
        token.save()
        cabinet = token.cabinet
        cabinet.name = token.token_name
        cabinet.last_synced_at, cabinet.status = now, "ready"
        cabinet.save()
        workspace = cabinet.workspace
        workspace.name = "VERA Studio · Команда магазина"
        workspace.save()
        workspace.organization.name = "VERA Studio · Учебный магазин"
        workspace.organization.save()
        products = state["cabinets"][token.seller_id]["products"]
        Statics.objects.filter(token=token).delete()
        for p_index, product in enumerate(products):
            article = str(product["nmID"])
            cp = CabinetProduct.objects.get(cabinet=cabinet, product__external_id=article)
            image = product["photos"][0]["big"] if product["photos"] else ""
            ProductSnapshot.objects.filter(cabinet_product=cp).delete()
            ProductSnapshot.objects.create(cabinet_product=cp, captured_at=now, stock=product["stock"],
                price=product["price"], sale_price=Decimal(product["price"]) * Decimal('.9'), data_quality="actual")
            ProductCost.objects.update_or_create(user=user, token=token, article_number=article,
                effective_from=today-timedelta(days=90), defaults={"cost_price": 250+p_index*40,
                    "packaging_cost": 18, "tax_rate": 6, "wb_commission_rate": 20, "logistics_cost": 42})
            records = []
            for offset in range(1, 46):
                orders = 5 + ((offset + p_index * 3) % 8) + max(0, 6 - offset // 7)
                buyouts = max(1, orders-2)
                price = Decimal(product["price"]) * Decimal('.9')
                clicks = 40 + orders * 5 + p_index * 8
                views = 1600 + orders * 120 + p_index * 250
                spend = 200 + orders * 25 + p_index * 20
                records.append(Statics(user=user, token=token, token_name=token.token_name,
                    article_number_WB=article, article_number_seller=product["vendorCode"], product_name=product["title"], img_url=image,
                    date=today-timedelta(days=offset), total_num_orders=orders, total_sum_orders=int(price*orders),
                    total_views=views, total_clicks=clicks, total_basket=orders*3, adv_expenses=spend,
                    views_PK=int(views*.7), clicks_PK=int(clicks*.7), basket_PK=orders*2,
                    orders_num_PK=max(1,orders-3), orders_sum_PK=int(price*max(1,orders-3)),
                    buyouts_num=buyouts, buyouts_sum=price*buyouts-Decimal('3.50'),
                    openCardCount=clicks, addToCartCount=orders*3, avg_spp=12,
                    comments="Обновлено главное фото — наблюдаем конверсию" if offset == 4 and p_index == 0 else ""))
            Statics.objects.bulk_create(records)
        supplier = Supplier.objects.create(token=token, name="Ателье Север", contact="Мария · supply@example.test", lead_time_days=14, pack_size=10, minimum_order=30)
        save_order(token,user,{"reference":"VERA-PO-001","supplier_id":supplier.id,"status":"placed",
            "ordered_on":(today-timedelta(days=3)).isoformat(),"expected_on":(today+timedelta(days=11)).isoformat(),
            "lines":[{"article":str(products[1]["nmID"]),"quantity":120,"purchase_cost":"290","pack_size":10,"minimum_order":30}],
            "payments":[{"date":today.isoformat(),"amount":"17400"},{"date":(today+timedelta(days=10)).isoformat(),"amount":"17400"}]})
        rows = []
        for p_index, product in enumerate(products):
            for offset in range(1,8):
                price = product["price"]*.9
                rows.append({"rrdId": str(800000000000000 + index*10000 + p_index*100+offset), "rrDate":(today-timedelta(days=offset)).isoformat(),
                    "saleDt":(today-timedelta(days=offset)).isoformat(),"nmId":product["nmID"],"docTypeName":"Продажа", "sellerOperName":"Продажа", "quantity":1,
                    "retailAmount":price,"forPay":round(price*.8,2),"deliveryService":42,"storageFee":3,"deduction":0,"penalty":0,"paidAcceptance":0,"additionalPayment":0,"shkId":str(product["nmID"]*1000+offset)})
        import_report(token,user,rows,filename="VERA_учебный_финансовый_отчёт.json")
        if index == 0:
            upload=[{**rows[0],"rrdId":"899999999999001"}]
            (directory/"financial-import.json").write_text(json.dumps(upload,ensure_ascii=False,indent=2),encoding="utf-8")
        AutoReplyRule.objects.update_or_create(user=user,token=token, defaults={"name":"Забота о покупателях VERA","ratings":[4,5],"is_enabled":True,
            "daily_limit":20,"only_unanswered":True,"common_pool":["Спасибо за ваш отзыв! Рады, что вы оценили хлопок и посадку. С заботой, команда VERA.","Благодарим за выбор VERA Studio! Носите с удовольствием."],"article_pools":{str(products[0]["nmID"]):["Спасибо! Мы особенно внимательно выбирали хлопок для этой модели. Будем рады видеть вас снова."]}})
        rule=SeoTrackingRule.objects.create(user=user,token=token,name="VERA · Базовая футболка",article_id=str(products[0]["nmID"]),keywords=["футболка хлопок", "футболка оверсайз", "базовая футболка"],is_enabled=False,last_status="completed",last_run_at=now)
        for offset in range(7):
            for k,keyword in enumerate(rule.keywords):
                snapshot=SeoTrackingSnapshot.objects.create(user=user,token=token,rule=rule,article_id=rule.article_id,keyword=keyword,rank=11+offset*2+k*3,page=1,position=11+offset*2+k*3,region_name="Москва")
                SeoTrackingSnapshot.objects.filter(pk=snapshot.pk).update(created_at=now-timedelta(days=offset))
        for name, role in [("Елена Смирнова","analyst"),("Михаил Орлов","ads_manager"),("София Волкова","content_manager")]:
            login="guide-"+role
            member,_=User.objects.get_or_create(username=login,defaults={"email":login+"@example.test","first_name":name.split()[0],"last_name":name.split()[1]})
            UserProfile.objects.get_or_create(user=member,defaults={"email_verified_at":now})
            Membership.objects.get_or_create(workspace=workspace,user=member,defaults={"role":role,"invited_by":user})
        for title,priority,days in [("Пополнить остаток базовой футболки","high",2),("Подготовить новые фотографии коллекции","normal",5),("Проверить рекламные расходы за неделю","normal",1)]:
            WorkspaceTask.objects.create(workspace=workspace,title=title,priority=priority,due_date=today+timedelta(days=days),created_by=user,assignee=user)
        Notification.objects.create(workspace=workspace,title="Базовая футболка: запас требует внимания",message="В учебном примере остаток второго артикула ниже плановой потребности. Проверьте поставку и бюджет.",kind="guide_stock",severity="warning",action_url="/leftovers")
        AuditEvent.objects.create(workspace=workspace,actor=user,action="product.cost_updated",entity_type="product",entity_id=str(products[0]["nmID"]),reason="Учебный пример: обновление упаковки",before={"packaging_cost":15},after={"packaging_cost":18})
        for policy in AutomationPolicy.objects.filter(cabinet=cabinet):
            AutomationRun.objects.create(policy=policy,actor=user,entity_id=str(products[0]["nmID"]),before={"price":900},after={"price":900},reason="Учебная история: проверка без изменения значения",status="applied")
        test=ABTest.objects.create(user=user,token=token,name="VERA · Главное фото · Учебный результат",nm_id=str(products[0]["nmID"]),status="completed",
            interval_minutes=30,transition_minutes=5,rotation_mode="balanced",campaign_ids=[str(int(token.seller_id)+1000)],
            settings={"min_views":1000,"min_clicks":30,"max_cycles":4,"confidence_level":.95,"business_timezone":"Europe/Moscow"},
            started_at=now-timedelta(days=2),completed_at=now-timedelta(days=1),current_cycle=4,current_interval_number=8)
        for position, variant_name in enumerate(["Фото A · Базовая подача","Фото B · Акцент на хлопке"]):
            views=12000
            clicks=360+position*96
            variant=ABTestVariant.objects.create(test=test,name=variant_name,position=position,source_url=products[position]["photos"][0]["big"] if products[position]["photos"] else "",
                total_views=views,total_clicks=clicks,total_orders=48+position*9,total_atbs=120+position*30,total_cost=Decimal('2400'),total_exposure_seconds=7200)
            for cycle in range(1,5):
                start=now-timedelta(days=2)+timedelta(hours=(cycle-1)*2+position)
                ABTestInterval.objects.create(test=test,variant=variant,cycle_number=cycle,sequence_number=(cycle-1)*2+position+1,started_at=start,ended_at=start+timedelta(minutes=30),actual_duration_seconds=1800,
                    views_delta=views//4,clicks_delta=clicks//4,atbs_delta=(120+position*30)//4,orders_delta=12+position*2,cost_delta=600,status="valid",is_valid=True)
        conversation=SupportConversation.objects.create(requester=user,workspace=workspace,subject="Как проверить маржу перед изменением цены?",status="waiting_user",last_message_at=now)
        SupportMessage.objects.create(conversation=conversation,sender=user,author_role="customer",body="Подскажите, где увидеть влияние расходов на допустимую цену?")
        SupportMessage.objects.create(conversation=conversation,sender=None,author_role="support",body="Откройте юнит-экономику и заполните расходы с нужной даты. Затем проверьте общую коммерческую стратегию и предпросмотр репрайсера.")
    # Admin-only tools are shown with a separate clearly labelled operator login.
    admin,_=User.objects.get_or_create(username="guide-admin",defaults={"email":"admin@example.test","is_staff":True,"is_superuser":True})
    admin.set_password("Glado-Simulator-123!");admin.save()
    UserProfile.objects.get_or_create(user=admin,defaults={"email_verified_at":now})
    for token in tokens:
        Membership.objects.get_or_create(workspace=token.cabinet.workspace,user=admin,defaults={"role":"admin"})
    (directory/"context.json").write_text(json.dumps({"cabinet":tokens[0].id,"second_cabinet":tokens[1].id,"article":"101","today":today.isoformat(),"workspace":tokens[0].cabinet.workspace_id}),encoding="utf-8")
    print("Video guide: two cabinets, 12 products, 45 days, finance/procurement/team/SEO/AB examples seeded.")


if __name__ == "__main__":
    main()
