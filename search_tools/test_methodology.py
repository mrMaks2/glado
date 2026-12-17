from contextlib import contextmanager
from unittest.mock import Mock, patch
from django.test import SimpleTestCase
from .services import _search_page, find_article_rank


class PublicSearchMethodologyTests(SimpleTestCase):
    def test_invalid_schema_is_not_not_found(self):
        for payload in ({},{'error':'blocked'},{'data':{'products':None}},{'data':{'products':[{}]}}):
            with self.subTest(payload=payload),patch('search_tools.services._search_page',return_value=payload):
                with self.assertRaises(ValueError): find_article_rank('fixture','123456',max_pages=1)

    def test_valid_empty_result_has_bounded_not_found_metadata(self):
        with patch('search_tools.services._search_page',return_value={'data':{'products':[]}}):
            result=find_article_rank('fixture','123456',max_pages=3)
        self.assertIsNone(result['rank'])
        self.assertEqual(result['raw_payload']['examined_results'],0)
        self.assertEqual(result['raw_payload']['searched_pages'],1)
        self.assertFalse(result['raw_payload']['organic_position_verified'])

    def test_every_retry_enters_the_shared_allowance(self):
        entries=[]
        @contextmanager
        def allowance(token, *, source):
            self.assertEqual(source, "search")
            entries.append(token); yield {}
        server_error=Mock(status_code=500,headers={})
        success=Mock(status_code=200,json=lambda:{'data':{'products':[]}})
        session=Mock(); session.get.side_effect=[server_error,success]
        with patch('search_tools.services.parser_allowance',allowance),patch('search_tools.services.time.sleep'):
            _search_page(session,'fixture',1,'-1257786',billing_token='fixture-owner')
        self.assertEqual(entries,['fixture-owner','fixture-owner'])

    def test_standalone_call_cannot_request_unbounded_depth(self):
        with self.assertRaises(ValueError): find_article_rank('fixture','123456',max_pages=1000000)
