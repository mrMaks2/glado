"""Conditional comparisons of event counts; no causal claim for sequential data."""
import math


def compare_proportions(first_successes, first_total, second_successes, second_total):
    values = (first_successes, first_total, second_successes, second_total)
    if any(not isinstance(value, int) or value < 0 for value in values):
        return {"p_value": None, "test_method": "unavailable", "reason": "invalid_counts"}
    a, n1, b, n2 = values
    if not n1 or not n2 or a > n1 or b > n2:
        return {"p_value": None, "test_method": "unavailable", "reason": "invalid_counts"}
    pooled = (a + b) / (n1 + n2)
    if pooled in (0, 1):
        return {"p_value": 1.0, "test_method": "identical_boundary", "reason": ""}
    expected = (n1 * pooled, n2 * pooled, n1 * (1 - pooled), n2 * (1 - pooled))
    if min(expected) >= 5:
        variance = pooled * (1 - pooled) * (1 / n1 + 1 / n2)
        z = (a / n1 - b / n2) / math.sqrt(variance)
        return {"p_value": math.erfc(abs(z) / math.sqrt(2)), "test_method": "pooled_z", "reason": ""}
    successes, total = a + b, n1 + n2
    low, high = max(0, successes - n2), min(n1, successes)
    # A hostile or pathological table must not monopolize a worker.
    if high - low + 1 > 10000:
        return {"p_value": None, "test_method": "unavailable", "reason": "sparse_table_limit"}

    def log_choose(n, k):
        return math.lgamma(n + 1) - math.lgamma(k + 1) - math.lgamma(n - k + 1)

    denominator = log_choose(total, successes)

    def log_probability(x):
        return log_choose(n1, x) + log_choose(n2, successes - x) - denominator

    observed = log_probability(a)
    # Two-sided Fisher: sum tables no more likely than the observed table.
    p = math.fsum(math.exp(value) for x in range(low, high + 1)
                  if (value := log_probability(x)) <= observed + 1e-9)
    return {"p_value": min(1.0, p), "test_method": "fisher_two_sided", "reason": ""}
