"""Reproducible capacity model for the WB Basic Token request budget.

The model deliberately counts request buckets, not products.  GlaDO stores
daily facts in PostgreSQL and batches the remaining WB reads, so product count
only affects the content and sales-funnel batch counts.
"""

from dataclasses import asdict, dataclass
from math import ceil
import random

from common.wb_api import WB_API_RATE_LIMIT_RULES, basic_rate_limit_interval


SECONDS_PER_DAY = 24 * 60 * 60
CAPACITY_GROUPS = {
    "statistics:orders",
    "statistics:sales",
    "promotion:expenses",
    "promotion:campaign-count",
    "promotion:campaigns",
    "promotion:fullstats",
    "content",
    "analytics",
    "analytics:search-texts",
    "prices",
    "feedbacks",
}


@dataclass(frozen=True)
class BasicCapacityScenario:
    users: int = 1000
    tokens_per_user: int = 5
    products_per_token: int = 100
    campaigns_per_token: int = 50
    tokens_sharing_seller_limit: int = 1
    database_hit_ratio: float = 0.95
    shared_cache_hit_ratio: float = 0.85
    interactive_reads_per_token: int = 40
    autobidder_enabled_ratio: float = 0.35
    repricer_enabled_ratio: float = 0.40
    repricer_api_fallback_ratio: float = 0.08
    auto_reply_enabled_ratio: float = 0.25
    transient_retry_probability: float = 0.02
    max_retries: int = 3
    samples: int = 20_000
    seed: int = 739_2026

    @property
    def seller_limit_groups(self):
        tokens = self.users * self.tokens_per_user
        return ceil(tokens / max(self.tokens_sharing_seller_limit, 1))


def basic_daily_capacities():
    """Return daily capacities derived from the limiter used in production."""

    capacities = {}
    for _prefix, group, regular_interval in WB_API_RATE_LIMIT_RULES:
        if group not in CAPACITY_GROUPS:
            continue
        basic_interval = basic_rate_limit_interval(_prefix, regular_interval)
        capacities[group] = int(SECONDS_PER_DAY // basic_interval)
    return capacities


def _empty_load():
    return {group: 0 for group in CAPACITY_GROUPS}


def _add(target, source):
    for group, value in source.items():
        target[group] += int(value)


def _binomial(rng, trials, probability):
    if trials <= 0 or probability <= 0:
        return 0
    if probability >= 1:
        return trials
    return sum(1 for _ in range(int(trials)) if rng.random() < probability)


def _apply_retries(rng, request_count, probability, max_retries):
    """Count independent retry attempts, capped exactly like the request client."""

    total = int(request_count)
    retry_candidates = int(request_count)
    for _attempt in range(max(0, int(max_retries))):
        retry_candidates = _binomial(rng, retry_candidates, probability)
        total += retry_candidates
        if retry_candidates == 0:
            break
    return total


def token_daily_load(scenario, rng, *, force_all_automations=False):
    """Generate one token-day using the current GlaDO schedules and batch sizes."""

    load = _empty_load()
    product_batches = max(1, ceil(scenario.products_per_token / 100))
    analytics_batches = max(1, ceil(scenario.products_per_token / 20))
    campaign_batches = max(1, ceil(max(scenario.campaigns_per_token, 1) / 50))

    # One incremental synchronization. Orders, sales, ad spend and the
    # campaign catalogue are then read from PostgreSQL by dashboard tools.
    load["statistics:orders"] += 1
    load["statistics:sales"] += 1
    load["promotion:expenses"] += 1
    load["promotion:campaign-count"] += 1
    load["promotion:campaigns"] += campaign_batches * 4
    load["promotion:fullstats"] += campaign_batches
    load["content"] += product_batches
    load["analytics"] += analytics_batches

    autobidder_enabled = force_all_automations or rng.random() < scenario.autobidder_enabled_ratio
    repricer_enabled = force_all_automations or rng.random() < scenario.repricer_enabled_ratio
    auto_reply_enabled = force_all_automations or rng.random() < scenario.auto_reply_enabled_ratio

    if autobidder_enabled:
        # 24 hourly recalculations plus 144 budget checks (every ten minutes).
        load["promotion:fullstats"] += 168 * campaign_batches
        load["promotion:campaigns"] += 24 * campaign_batches
    if repricer_enabled:
        # DOM is the primary source. Prices API is used only for failed DOM
        # refreshes and accepts up to 1000 nmIDs in the current implementation.
        load["prices"] += _binomial(
            rng,
            24 * max(1, ceil(scenario.products_per_token / 1000)),
            scenario.repricer_api_fallback_ratio,
        )
    if auto_reply_enabled:
        load["feedbacks"] += 96

    # Most screen reads are local DB reads. Only the remaining cache misses are
    # spread across safe read endpoints.
    external_probability = (
        (1 - scenario.database_hit_ratio)
        * (1 - scenario.shared_cache_hit_ratio)
    )
    external_reads = _binomial(
        rng,
        scenario.interactive_reads_per_token,
        external_probability,
    )
    interactive_groups = ("analytics", "content", "promotion:campaigns", "prices")
    for _ in range(external_reads):
        load[interactive_groups[rng.randrange(len(interactive_groups))]] += 1

    return {
        group: _apply_retries(
            rng,
            count,
            scenario.transient_retry_probability,
            scenario.max_retries,
        )
        for group, count in load.items()
    }


def worst_case_retry_load(scenario):
    """Bounded stress case: all automations enabled and every call uses all retries."""

    rng = random.Random(scenario.seed)
    one_token = token_daily_load(scenario, rng, force_all_automations=True)
    multiplier = scenario.max_retries + 1
    # token_daily_load applied only the configured probabilistic retries. Build
    # the no-retry baseline again before applying the deterministic upper bound.
    no_retry = BasicCapacityScenario(
        **{
            **asdict(scenario),
            "transient_retry_probability": 0,
        }
    )
    one_token = token_daily_load(no_retry, random.Random(scenario.seed), force_all_automations=True)
    return {
        group: count * multiplier * scenario.tokens_sharing_seller_limit
        for group, count in one_token.items()
    }


def simulate_basic_capacity(scenario):
    """Monte-Carlo one seller-limit group and report capacity headroom."""

    rng = random.Random(scenario.seed)
    capacities = basic_daily_capacities()
    critical = 0
    low_headroom = 0
    maximum_utilizations = []
    group_totals = _empty_load()
    bottlenecks = {group: 0 for group in CAPACITY_GROUPS}

    for _sample in range(scenario.samples):
        sample_load = _empty_load()
        for _token in range(scenario.tokens_sharing_seller_limit):
            _add(sample_load, token_daily_load(scenario, rng))
        for group, count in sample_load.items():
            group_totals[group] += count
        utilizations = {
            group: sample_load[group] / capacity
            for group, capacity in capacities.items()
        }
        bottleneck = max(utilizations, key=utilizations.get)
        bottlenecks[bottleneck] += 1
        maximum = utilizations[bottleneck]
        maximum_utilizations.append(maximum)
        critical += int(maximum >= 1)
        low_headroom += int(maximum >= 0.8)

    maximum_utilizations.sort()

    def percentile(fraction):
        index = min(int((len(maximum_utilizations) - 1) * fraction), len(maximum_utilizations) - 1)
        return maximum_utilizations[index]

    stress_load = worst_case_retry_load(scenario)
    stress_utilizations = {
        group: stress_load[group] / capacity
        for group, capacity in capacities.items()
    }
    stress_bottleneck = max(stress_utilizations, key=stress_utilizations.get)
    return {
        "scenario": asdict(scenario),
        "seller_limit_groups": scenario.seller_limit_groups,
        "daily_capacities": capacities,
        "mean_requests": {
            group: round(total / scenario.samples, 2)
            for group, total in group_totals.items()
        },
        "critical_probability": critical / scenario.samples,
        "low_headroom_probability": low_headroom / scenario.samples,
        "maximum_utilization": {
            "p50": percentile(0.50),
            "p95": percentile(0.95),
            "p99": percentile(0.99),
            "max": maximum_utilizations[-1],
        },
        "most_common_bottleneck": max(bottlenecks, key=bottlenecks.get),
        "bounded_retry_stress": {
            "critical": stress_utilizations[stress_bottleneck] >= 1,
            "bottleneck": stress_bottleneck,
            "utilization": stress_utilizations[stress_bottleneck],
            "requests": stress_load[stress_bottleneck],
            "capacity": capacities[stress_bottleneck],
        },
    }
