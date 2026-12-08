import unittest
from agent_common import allowed_path, aws_configuration, dispatch, AgentFailure
from agent_inference import Usage
from profiles import PUBLIC, PROFILES, MODEL, REGION

class BindingTests(unittest.TestCase):
    def test_one_repository_only(self):
        self.assertEqual(list(PROFILES), [PUBLIC.repository])
        self.assertEqual(PUBLIC.visibility, "public")
        self.assertEqual(PUBLIC.role, f"github-ergo-{PUBLIC.repository_id}-invoke")
        aws_configuration(PUBLIC, {"ERGO_REGION": REGION, "ERGO_MODEL_ID": MODEL})
    def test_controls_and_fixtures_are_not_writable(self):
        for path in ("AGENTS.override.md", "webpack.config.js", "setup.py", ".github/workflows/ergo-agent.yml", "fixtures/answer.py"):
            self.assertFalse(allowed_path(PUBLIC, path, access="write"))
        self.assertTrue(allowed_path(PUBLIC, "src/example.cpp", access="create"))
    def test_native_call_allowance_is_not_reset_between_requests(self):
        usage = Usage()
        for _ in range(6):
            usage.reserve({"modelId": MODEL})
        with self.assertRaises(AgentFailure):
            usage.reserve({"modelId": MODEL})
