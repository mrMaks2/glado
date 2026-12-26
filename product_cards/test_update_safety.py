from copy import deepcopy
from types import SimpleNamespace as NS
from unittest.mock import patch
from django.test import SimpleTestCase
from .services import ProductCardAPIError, card_edit_version, reorder_product_images, update_product_card


class ProductUpdateSafetyTests(SimpleTestCase):
    def setUp(self):
        self.token=NS(user=NS(),wb_api_token='synthetic-inert-test')
        self.card={'nmID':123456,'vendorCode':'fixture','title':'original','brand':'keep-brand',
                   'description':'keep-description','dimensions':{'width':10},
                   'characteristics':[{'id':1,'value':['keep']}], 'sizes':[{'chrtID':1,'skus':['12345678']}],
                   'photos':[{'big':'https://example.test/a.jpg'},{'big':'https://example.test/b.jpg'}]}

    def test_partial_update_preserves_all_omitted_values(self):
        with patch('product_cards.services.is_demo_token',return_value=False), \
             patch('product_cards.services.fetch_product_card',return_value=self.card) as fetch, \
             patch('product_cards.services._post_wb_json',return_value={}) as send:
            result=update_product_card(self.token,{'nmID':123456,'title':'new-title','expected_version':card_edit_version(self.card)})
        self.assertTrue(fetch.call_args.kwargs['fresh'])
        payload=send.call_args.args[2][0]
        self.assertEqual(payload['title'],'new-title')
        for key in ('brand','vendorCode','description','dimensions','characteristics','sizes'):
            self.assertEqual(payload[key],self.card[key])
        self.assertEqual(result['status'],'pending_confirmation')

    def test_missing_and_stale_version_never_send(self):
        for version in (None,'stale-version'):
            with self.subTest(version=version), patch('product_cards.services.fetch_product_card',return_value=self.card), \
                 patch('product_cards.services._post_wb_json') as send:
                with self.assertRaises(ProductCardAPIError) as error:
                    update_product_card(self.token,{'nmID':123456,'title':'new-title','expected_version':version})
                self.assertEqual(error.exception.status_code,409)
                send.assert_not_called()

    def test_gallery_requires_bijective_permutation(self):
        with patch('product_cards.services.is_demo_token',return_value=False), \
             patch('product_cards.services.fetch_product_card',return_value=self.card), \
             patch('product_cards.services._post_wb_json') as send:
            with self.assertRaises(ProductCardAPIError):
                reorder_product_images(NS(),self.token,123456,[{'oldIndex':0},{'oldIndex':0}])
            send.assert_not_called()

    def test_repeated_original_urls_are_not_deleted(self):
        card=deepcopy(self.card); card['photos'][1]=card['photos'][0]
        with patch('product_cards.services.is_demo_token',return_value=False), \
             patch('product_cards.services.fetch_product_card',return_value=card), \
             patch('product_cards.services._post_wb_json') as send:
            reorder_product_images(NS(),self.token,123456,[{'oldIndex':1},{'oldIndex':0}])
        self.assertEqual(send.call_args.args[2]['data'],['https://example.test/a.jpg']*2)
