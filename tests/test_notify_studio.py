import os
import unittest
from unittest.mock import patch
from urllib.error import URLError

import notify_studio


class ProductionCheckTests(unittest.TestCase):
    def test_matching_production_needs_no_deploy_hook(self):
        with patch.object(notify_studio, "published", return_value=True), patch.object(notify_studio, "urlopen") as post:
            notify_studio.main()
            post.assert_not_called()

    def test_mismatch_triggers_one_build_and_waits_for_the_digest(self):
        hook = "https://api.vercel.com/v1/integrations/deploy/test-only"
        with patch.dict(os.environ, STUDIO_DEPLOY_HOOK=hook), \
                patch.object(notify_studio, "published", side_effect=[False, False, True]) as verify, \
                patch.object(notify_studio, "urlopen") as post, patch.object(notify_studio.time, "sleep"):
            post.return_value.__enter__.return_value.status = 201
            notify_studio.main()
            self.assertEqual(post.call_count, 1)
            self.assertEqual(post.call_args.args[0].method, "POST")
            self.assertEqual(verify.call_args_list, [verify.call_args] * 3)

    def test_hook_failure_hides_the_private_url(self):
        hook = "https://api.vercel.com/v1/integrations/deploy/test-only"
        with patch.dict(os.environ, STUDIO_DEPLOY_HOOK=hook), \
                patch.object(notify_studio, "published", return_value=False), \
                patch.object(notify_studio, "urlopen", side_effect=URLError(hook)), \
                self.assertRaises(SystemExit) as caught:
            notify_studio.main()
        self.assertNotIn(hook, str(caught.exception))
