from django.test import SimpleTestCase
from common.wb_campaigns import CAMPAIGNS_URL, campaign_request_params, campaign_response


class CampaignV3ContractTests(SimpleTestCase):
    def test_explicit_ids_use_new_parameter_without_incompatible_filters(self):
        self.assertEqual(campaign_request_params(CAMPAIGNS_URL, {'ids': '7,8', 'statuses': '9'}), {'advertIds': '7,8'})

    def test_money_stays_in_kopecks_and_combined_is_not_fabricated_as_search(self):
        payload = {'next': '', 'adverts': [{'advertId': 7, 'status': 9,
            'settings': {'name': 'Test', 'paymentType': 'cpm', 'placements': ['combined']},
            'nms': [{'nmId': 101, 'bids': [{'type': 'combined', 'value': 65001}]}]}]}
        result = campaign_response(CAMPAIGNS_URL, payload)['adverts'][0]
        self.assertEqual(result['id'], 7)
        self.assertEqual(result['nms'], [101])
        self.assertEqual(result['nm_settings'][0]['bids_kopecks'], {'combined': 65001})
        self.assertNotIn('search', result['settings']['placements'])

    def test_incomplete_response_cannot_be_used_as_complete_campaign_state(self):
        with self.assertRaises(ValueError):
            campaign_response(CAMPAIGNS_URL, {'adverts': [], 'next': 'more'})
