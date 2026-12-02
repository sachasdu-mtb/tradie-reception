"""Regression tests for Workbench-only end-of-speech protection.

These verify TwiML and extraction, not a real telephone audio recording.
"""
import os
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from xml.etree import ElementTree as ET

for key in ("GOOGLE_SHEET_ID", "TWILIO_ACCOUNT_SID", "TWILIO_AUTH_TOKEN",
            "ANTHROPIC_API_KEY"):
    os.environ.setdefault(key, "test")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import main

WB = {"phone_number": "+61485050078", "business_name": "Workbench"}
DEMO = {"phone_number": "+61485067607", "business_name": "Sunshine Plumbing"}
REPORTED_REPLY = (
    "Sure thing. What does your business do, and what emails are you looking to automate?"
)


def state(tradie):
    return {"tradie": tradie, "from": "+61400000001", "to": tradie["phone_number"],
            "history": [], "transcript_lines": [], "turn_count": 1, "ended": False}


class PlaybackTests(unittest.TestCase):
    def assert_protected(self, response):
        root = ET.fromstring(response.get_data(as_text=True))
        self.assertEqual(root[0].tag, "Say")
        self.assertEqual(root[1].tag, "Gather")
        self.assertEqual(list(root[1]), [])
        self.assertEqual(root[0][-1].tag, "break")
        self.assertEqual(root[0][-1].attrib, {"time": "250ms"})
        return root

    def test_reported_reply_is_complete_before_empty_gather(self):
        with main.app.test_request_context("/voice/reply"):
            response = main._voice_turn_reply(
                "CA_word", state(WB), "I'd like to automate emails", REPORTED_REPLY)
        root = self.assert_protected(response)
        self.assertEqual(root[0].text, REPORTED_REPLY)
        self.assertEqual(root[0].attrib["voice"], main.VOICE_NAME)

    def test_main_line_greeting_is_protected(self):
        with patch.object(main, "find_tradie", return_value=WB):
            response = main.app.test_client().post("/voice", data={
                "CallSid": "CA_start", "From": "+61400000001", "To": WB["phone_number"]})
        self.assert_protected(response)
        main._voice_state.pop("CA_start", None)

    def test_main_line_close_question_is_protected(self):
        with main.app.test_request_context("/voice/reply"), \
                patch.object(main, "_finalise_call"):
            response = main._voice_close("CA_close_guard", state(WB),
                                         "I'll pass that on.", "end_tag")
        root = self.assert_protected(response)
        self.assertEqual(root[1].attrib["timeout"], "4")
        main._voice_state.pop("CA_close_guard", None)

    def test_main_line_silence_retry_is_protected(self):
        main._voice_state["CA_silent_guard"] = dict(state(WB), turn_count=0)
        response = main.app.test_client().post("/voice/turn",
            data={"CallSid": "CA_silent_guard", "SpeechResult": ""})
        self.assert_protected(response)
        main._voice_state.pop("CA_silent_guard", None)

    def test_plumbing_route_keeps_nested_prompt_and_no_padding(self):
        for number in ("+61485067607", "+14695186052", "+61400000000"):
            with self.subTest(number=number):
                tradie = dict(DEMO, phone_number=number)
                with main.app.test_request_context("/voice/reply", data={"To": number}):
                    response = main._voice_turn_reply(
                        "CA_demo_guard", state(tradie), "Blocked drain", "Please text us.")
                root = ET.fromstring(response.get_data(as_text=True))
                self.assertEqual(root[0].tag, "Gather")
                self.assertEqual(root[0][0].tag, "Say")
                self.assertEqual(root[0][0].text, "Please text us.")
                self.assertEqual(list(root[0][0]), [])

    def test_user_content_is_escaped_not_treated_as_ssml(self):
        with main.app.test_request_context("/voice/reply"):
            response = main._voice_turn_reply(
                "CA_escape", state(WB), "test", 'Use <script> & "quotes"?')
        root = self.assert_protected(response)
        self.assertEqual(root[0].text, 'Use <script> & "quotes"?')
        self.assertEqual(len(root[0]), 1)

    def test_existing_gather_output_is_byte_for_byte_preserved_by_default(self):
        with main.app.test_request_context("/voice", data={"To": DEMO["phone_number"]}):
            result = main._voice_gather("/voice/turn", "What do you need?")
        expected = (
            '<Gather input="speech" action="/voice/turn" method="POST" '
            'speechTimeout="1" language="en-AU" speechModel="deepgram_nova-3">'
            '<Say voice="Google.en-AU-Neural2-C" language="en-AU">'
            'What do you need?</Say></Gather>'
        )
        self.assertEqual(result, expected)

    def test_brief_is_requested_as_structured_tool_input_not_free_text_json(self):
        fields = ("contact", "business", "problem", "current_process", "tools",
                  "impact", "desired_outcome", "next_step")
        payload = {field: "Not captured" for field in fields}
        payload.update(contact="Alex", business="Example Repairs",
                       problem="Retyping email bookings")
        captured = {}

        def create(**kwargs):
            captured.update(kwargs)
            return SimpleNamespace(content=[
                SimpleNamespace(type="text", text="Here is the requested brief:"),
                SimpleNamespace(type="tool_use", name="record_discovery_brief", input=payload),
            ])

        fake = SimpleNamespace(messages=SimpleNamespace(create=create))
        fake.with_options = lambda **kwargs: fake
        with patch.object(main, "anthropic_client", fake), \
                patch.object(main, "send_to_owner") as send:
            main.send_voice_summary(WB, "+61400000001",
                                    ["Customer: I'm Alex at Example Repairs."])
        self.assertEqual(captured["tool_choice"],
                         {"type": "tool", "name": "record_discovery_brief"})
        self.assertEqual(set(captured["tools"][0]["input_schema"]["required"]),
                         set(fields))
        self.assertIn("Problem: Retyping email bookings", send.call_args.args[1])
        self.assertNotIn("unavailable", send.call_args.args[1])


if __name__ == "__main__":
    unittest.main()
