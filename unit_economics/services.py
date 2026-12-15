"""Cabinet and date scoped cost lookup, including the cabinet owner's legacy costs."""

from bisect import bisect_right
from collections import defaultdict

from django.db.models import Q

from .calculations import calculate_economics
from .models import ProductCost


class CostResolver:
    def __init__(self, tokens):
        tokens = list(tokens)
        self.owners = {token.id: token.user_id for token in tokens}
        self.versions = defaultdict(list)
        self.dates = defaultdict(list)
        costs = ProductCost.objects.filter(
            Q(token_id__in=self.owners)
            | Q(token__isnull=True, user_id__in=self.owners.values())
        ).order_by("effective_from", "id")
        for cost in costs:
            key = (
                ("token", cost.token_id, cost.article_number)
                if cost.token_id
                else ("user", cost.user_id, cost.article_number)
            )
            self.versions[key].append(cost)
            self.dates[key].append(cost.effective_from)

    def get(self, token_id, article, on_date):
        for key in (
            ("token", token_id, str(article)),
            ("user", self.owners.get(token_id), str(article)),
        ):
            index = bisect_right(self.dates[key], on_date) - 1
            if index >= 0:
                return self.versions[key][index]
        return None


def economics_for_stat(row, resolver):
    cost = resolver.get(row.token_id, row.article_number_WB, row.date)
    result = calculate_economics(
        revenue=row.total_sum_orders,
        orders=row.total_num_orders,
        buyouts_sum=row.buyouts_sum,
        buyouts_num=row.buyouts_num,
        ad_cost=row.adv_expenses,
        cost=cost,
    )
    result["ad_spend_source"] = getattr(row, "ad_spend_source", "legacy_unverified")
    return result
