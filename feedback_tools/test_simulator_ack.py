"""Real HTTP regression for empty successful WB reply acknowledgements."""

import json
import os
import tempfile
import threading
from pathlib import Path
from unittest.mock import patch

from django.core.cache import cache
from django.test import TestCase

from accounts.models import User
from api_tokens.models import UserWBToken
from api_tokens.security import token_fingerprint
from wb_simulator.server import create_server
from wb_simulator.tokens import issue_token
from .models import AutoReplyRule, FeedbackReplyLog
from .services import process_rule


class EmptySuccessfulReplyTests(TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.temp = tempfile.TemporaryDirectory(prefix="glado-wb-reply-")
        cls.server = create_server(port=0, state_path=Path(cls.temp.name) / "state.sqlite3", control_key="reply-test-control-key")
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=5)
        cls.temp.cleanup()
        super().tearDownClass()

    def test_204_is_logged_as_sent_and_is_not_sent_again(self):
        user = User.objects.create_user(username="reply-http", is_staff=True)
        credential = issue_token()
        token = UserWBToken.objects.create(user=user, token_name="Reply HTTP test", wb_api_token=credential,
            token_hash=token_fingerprint(credential), articul_numbers=["101", "102"])
        rule = AutoReplyRule.objects.create(user=user, token=token, common_pool=["Спасибо!"], ratings=[5], daily_limit=10)
        cache.clear()
        with patch.dict(os.environ, {"WB_SIMULATOR_URL": f"http://127.0.0.1:{self.server.server_port}"}):
            result = process_rule(rule, dry_run=False)
            repeated = process_rule(rule, dry_run=False)
        self.assertEqual(result["processed"], 2)
        self.assertTrue(all(item["status"] == "sent" for item in result["items"]))
        self.assertEqual(repeated["processed"], 0)
        self.assertEqual(FeedbackReplyLog.objects.filter(rule=rule, status="sent").count(), 2)
        writes = [r for r in self.server.store.value["journal"] if r["path"] == "/api/v1/feedbacks/answer"]
        self.assertEqual(len(writes), 2)
        self.assertEqual([r["status"] for r in writes], [204, 204])
        self.assertNotIn(credential, json.dumps(writes))
