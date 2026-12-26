"""Routes used by GlaDO. Add new contracts and handlers together."""

# method, host, path, token category bit, mutates seller data
CONTRACTS = [
    ("GET", "common-api.wildberries.ru", "/api/v1/seller-info", 0, False),
    ("POST", "content-api.wildberries.ru", "/content/v2/get/cards/list", 1, False),
    ("POST", "content-api.wildberries.ru", "/content/v2/cards/update", 1, True),
    ("POST", "content-api.wildberries.ru", "/content/v3/media/file", 1, True),
    ("POST", "content-api.wildberries.ru", "/content/v3/media/save", 1, True),
    ("GET", "discounts-prices-api.wildberries.ru", "/api/v2/list/goods/filter", 3, False),
    ("POST", "discounts-prices-api.wildberries.ru", "/api/v2/list/goods/filter", 3, False),
    ("POST", "discounts-prices-api.wildberries.ru", "/api/v2/upload/task", 3, True),
    ("GET", "discounts-prices-api.wildberries.ru", "/api/v2/history/tasks", 3, False),
    ("GET", "discounts-prices-api.wildberries.ru", "/api/v2/history/goods/task", 3, False),
    ("GET", "advert-api.wildberries.ru", "/adv/v1/promotion/count", 6, False),
    ("GET", "advert-api.wildberries.ru", "/api/advert/v2/adverts", 6, False),
    ("GET", "advert-api.wildberries.ru", "/api/advert/v3/adverts", 6, False),
    ("GET", "advert-api.wildberries.ru", "/adv/v3/fullstats", 6, False),
    ("GET", "advert-api.wildberries.ru", "/adv/v1/upd", 6, False),
    ("POST", "advert-api.wildberries.ru", "/api/advert/v1/bids/min", 6, False),
    ("GET", "advert-api.wildberries.ru", "/api/advert/v0/bids/recommendations", 6, False),
    ("PATCH", "advert-api.wildberries.ru", "/api/advert/v1/bids", 6, True),
    ("GET", "advert-api.wildberries.ru", "/adv/v0/pause", 6, True),
    ("GET", "advert-api.wildberries.ru", "/adv/v0/start", 6, True),
    ("GET", "statistics-api.wildberries.ru", "/api/v1/supplier/orders", 5, False),
    ("GET", "statistics-api.wildberries.ru", "/api/v1/supplier/sales", 5, False),
    ("GET", "seller-analytics-api.wildberries.ru", "/api/v1/warehouse_remains", 2, False),
    ("GET", "seller-analytics-api.wildberries.ru", "/api/v1/warehouse_remains/tasks/{id}/status", 2, False),
    ("GET", "seller-analytics-api.wildberries.ru", "/api/v1/warehouse_remains/tasks/{id}/download", 2, False),
    ("POST", "seller-analytics-api.wildberries.ru", "/api/analytics/v3/sales-funnel/products", 2, False),
    ("POST", "seller-analytics-api.wildberries.ru", "/api/v2/search-report/product/search-texts", 2, False),
    ("GET", "seller-analytics-api.wildberries.ru", "/api/v2/nm-report/downloads", 2, False),
    ("POST", "seller-analytics-api.wildberries.ru", "/api/v2/nm-report/downloads", 2, False),
    ("GET", "seller-analytics-api.wildberries.ru", "/api/v2/nm-report/downloads/file/{id}", 2, False),
    ("GET", "feedbacks-api.wildberries.ru", "/api/v1/feedbacks", 7, False),
    ("POST", "feedbacks-api.wildberries.ru", "/api/v1/feedbacks/answer", 7, True),
    ("GET", "card.wb.ru", "/cards/v4/detail", None, False),
    ("GET", "search.wb.ru", "/exactmatch/ru/common/v18/search", None, False),
    ("GET", "www.wildberries.ru", "/seller/{id}", None, False),
]


def match_contract(method, host, path):
    for contract in CONTRACTS:
        verb, domain, pattern, _, _ = contract
        if verb == method and domain == host:
            if path == pattern:
                return contract
            if "{id}" in pattern:
                prefix, suffix = pattern.split("{id}")
                if path.startswith(prefix) and path.endswith(suffix):
                    value = path[len(prefix):len(path) - len(suffix)]
                    if value and "/" not in value:
                        return contract
    return None
