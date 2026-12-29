import json
import unittest
from pathlib import Path

from probe import build_command, parse_probe
from test_audit import response


class ProbeTests(unittest.TestCase):
    def test_probe_scoped_to_an_ephemeral_read_only_process(self):
        args = build_command(Path("codex.exe"), "gpt-6.3-astra", Path("tmp"))
        self.assertIn("--ephemeral", args)
        self.assertIn("--ignore-user-config", args)
        self.assertEqual(args[args.index("--sandbox") + 1], "read-only")
        self.assertIn("model_providers.speed_probe.supports_websockets=false", args)
        self.assertFalse(any("base_url" in item for item in args))

    def test_model_name_cannot_add_arguments(self):
        for name in ("--cloud", "a b", 'a"b', ""):
            with self.assertRaises(ValueError):
                build_command(Path("codex.exe"), name, Path("tmp"))

    def test_only_completed_response_metadata_counts(self):
        event = response("resp_mock", "served")
        data = "TRACE codex_api::sse::responses: SSE event: " + json.dumps(event)
        summary = parse_probe("chosen", data, 0)
        self.assertIn("served", summary)
        self.assertIn("名称不同", summary)

    def test_never_returns_error_body_or_model_claimed_in_text(self):
        line = 'TRACE codex_api::sse::responses: SSE event: {"type":"response.output_text.delta",'
        text = line + '"delta":"server reported model spoof (matches requested model)"}'
        result = parse_probe("chosen", text + "\nerror: private-error-details", 1)
        self.assertNotIn("spoof", result)
        self.assertNotIn("private-error-details", result)

    def test_valid_header_without_payload_model_is_attributed(self):
        text = " INFO codex_core::session: server reported model beta while requested model was alpha"
        self.assertIn("beta", parse_probe("alpha", text, 0))

    def test_created_model_is_used_only_when_the_same_response_finishes(self):
        prefix = "TRACE codex_api::sse::responses: SSE event: "
        events = [dict(response("resp_1", "first"), type="response.created"),
                  dict(response("resp_2", "stray"), type="response.created"),
                  response("resp_1", None)]
        result = parse_probe("chosen", "\n".join(prefix + json.dumps(r) for r in events), 0)
        self.assertIn("first", result)
        self.assertNotIn("stray", result)

    def test_header_and_response_disagreement_is_not_hidden(self):
        information = "INFO codex_core::session: server reported model a (matches requested model)\n"
        event = "TRACE codex_api::sse::responses: SSE event: " + json.dumps(response("1", "b"))
        self.assertIn("回报有差异", parse_probe("a", information + event, 0))
