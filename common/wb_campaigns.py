"""WB campaign v3 boundary. Keep kopecks as kopecks until domain calculation."""
CAMPAIGNS_URL = 'https://advert-api.wildberries.ru/api/advert/v3/adverts'


def campaign_request_params(url, params):
    if url != CAMPAIGNS_URL:
        return params
    result = dict(params or {})
    ids = result.pop('ids', None)
    if ids is not None:
        result['advertIds'] = ids
    if result.get('advertIds'):
        return {'advertIds': result['advertIds']}
    if 'payment_type' in result:
        result['paymentType'] = result.pop('payment_type')
    return result


def campaign_response(url, payload):
    if url != CAMPAIGNS_URL or not isinstance(payload, dict):
        return payload
    if payload.get('next'):
        # Current callers request explicit batches of <=50 IDs. Never treat a
        # truncated response as complete or use it to change a missing bid.
        raise ValueError('WB campaign response is incomplete; pagination is required')
    rows = []
    for row in payload.get('adverts') or []:
        if 'advertId' not in row:
            rows.append(row)  # Legacy saved fixtures remain readable.
            continue
        settings = dict(row.get('settings') or {})
        placements = settings.get('placements') or []
        settings['payment_type'] = settings.get('paymentType')
        settings['placements'] = {name: True for name in placements} if isinstance(placements, list) else placements
        nms = row.get('nms') or []
        rows.append({**row, 'id': row['advertId'], 'settings': settings,
            'nm_settings': [{'nm_id': nm['nmId'], 'subject': nm.get('subject'),
                'bids_kopecks': {bid['type']: bid['value'] for bid in nm.get('bids') or []}}
                for nm in nms], 'nms': [nm['nmId'] for nm in nms], 'source_schema': 'wb-campaign-v3'})
    return {**payload, 'adverts': rows}
