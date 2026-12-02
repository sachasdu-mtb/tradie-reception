"""Main-line discovery regression tests. No live calls, messages or LLM requests."""
import hashlib
import json
import os
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

for key in ("GOOGLE_SHEET_ID", "TWILIO_ACCOUNT_SID", "TWILIO_AUTH_TOKEN",
            "ANTHROPIC_API_KEY"):
    os.environ.setdefault(key, "test")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import main

WB = {"phone_number": "+61485050078", "business_name": "Workbench",
      "owner_mobile": "+61400000999"}
PLUMBER = {"phone_number": "+61485067607",
           "business_name": "Sunshine Plumbing & Gas", "trade_type": "plumber",
           "service_area": "Sunshine Coast", "services_offered": "Blocked drains",
           "owner_mobile": "+61400000999"}
US = dict(PLUMBER, phone_number="+14695186052")
CLIENT = dict(PLUMBER, phone_number="+61400000000")
CALLER = "+61400000001"
TRANSCRIPT = [
    "Customer: I'm Alex at Example Repairs. We copy bookings from email to Xero.",
    "Joe: How much time does that take each week?",
    "Customer: About three hours. I'd like the details carried across for review.",
]
BRIEF = {
    "contact": "Alex", "business": "Example Repairs",
    "problem": "Retyping bookings", "current_process": "Email bookings copied to Xero",
    "tools": "Email, Xero", "impact": "About three hours a week, caller estimate",
    "desired_outcome": "Carry details across for review", "next_step": "Not captured",
}


class DiscoveryTests(unittest.TestCase):
    def test_prompts_discover_before_recommending(self):
        for channel in ("sms", "voice"):
            with self.subTest(channel=channel):
                prompt = main._build_system_prompt(WB, channel)
                for phrase in ("current process", "tools", "how often",
                               "time", "desired outcome", "one question",
                               "already", "price", "callback"):
                    self.assertIn(phrase, prompt.lower())
                self.assertNotIn("AI Adoption Audit", prompt)
                self.assertNotIn("AI Product Sprint", prompt)
                self.assertNotIn("ongoing AI partner", prompt)
                self.assertNotIn("then hand off:", prompt)
                self.assertNotIn("usually the same day", prompt)
                self.assertIn("scoped and quoted", prompt)
                self.assertIn("Do not promise", prompt)

    def test_voice_captures_and_confirms_without_forcing_sms(self):
        prompt = main._build_system_prompt(WB, "voice")
        self.assertIn("confirm", prompt.lower())
        self.assertNotIn("Do NOT try to take names", prompt)
        self.assertIn("35 words", prompt)
        self.assertIn("##END##", prompt)

    def test_sms_has_short_replies_and_end_marker(self):
        prompt = main._build_system_prompt(WB, "sms")
        self.assertIn("320", prompt)
        self.assertIn("##END##", prompt)
        self.assertNotIn("First reply: name the fit, give the price", prompt)

    def test_main_line_greeting_invites_discovery(self):
        with patch.object(main, "find_tradie", return_value=WB):
            response = main.app.test_client().post(
                "/voice", data={"CallSid": "CA_greeting", "From": CALLER,
                                "To": WB["phone_number"]})
        self.assertIn("make easier in your business", response.get_data(as_text=True))
        main._voice_state.pop("CA_greeting", None)

    def test_main_line_is_not_closed_at_old_five_turn_limit(self):
        state = {"tradie": WB, "from": CALLER, "to": WB["phone_number"],
                 "history": [], "transcript_lines": [], "turn_count": 5}
        with main.app.test_request_context("/voice/reply"), \
                patch.object(main, "_voice_close") as close:
            response = main._voice_turn_reply(
                "CA_discovery", state, "We use Xero", "How often do you do that?")
            self.assertIn("<Gather", response.get_data(as_text=True))
            close.assert_not_called()
            state["turn_count"] = main.WORKBENCH_DISCOVERY_TURN_LIMIT
            main._voice_turn_reply("CA_discovery", state, "Each day", "I'll pass that on.")
            close.assert_called_once()
            self.assertEqual(close.call_args.kwargs["ended_reason"], "turn_limit")

    def test_main_line_can_end_early(self):
        state = {"tradie": WB, "from": CALLER, "to": WB["phone_number"],
                 "history": [], "transcript_lines": [], "turn_count": 1}
        with main.app.test_request_context("/voice/reply"), \
                patch.object(main, "_voice_close") as close:
            main._voice_turn_reply("CA_short", state, "Just a callback",
                                   "I'll pass your request to Sacha.\n##END##")
            close.assert_called_once()
            self.assertEqual(close.call_args.kwargs["ended_reason"], "end_tag")

    def test_main_line_six_turn_webhook_conversation(self):
        speeches = ["We keep retyping enquiries", "From email to our job sheet",
                    "Email and Xero", "About three hours a week",
                    "Carry details across for review", "Alex, please call this number"]
        replies = [
            "How do you handle that now?", "Which tools do you use?",
            "Roughly how much time does that take?",
            "What would you want to happen instead?",
            "So you'd like less retyping, with a review before anything is sent?",
            "I'll pass that to Sacha for follow-up.\n##END##",
        ]
        sid = "CA_full_discovery"
        client = main.app.test_client()
        with patch.object(main, "find_tradie", return_value=WB), \
                patch.object(main, "generate_reply", side_effect=replies) as generate, \
                patch.object(main, "_finalise_call") as finalise:
            client.post("/voice", data={"CallSid": sid, "From": CALLER,
                                      "To": WB["phone_number"]})
            for index, speech in enumerate(speeches):
                response = client.post("/voice/turn",
                    data={"CallSid": sid, "SpeechResult": speech})
                self.assertIn("/voice/reply", response.get_data(as_text=True))
                response = client.post("/voice/reply", data={"CallSid": sid})
                text = response.get_data(as_text=True)
                self.assertNotIn("##END##", text)
                if index < len(speeches) - 1:
                    finalise.assert_not_called()
            finalise.assert_called_once()
            original_state = finalise.call_args.args[1]
            self.assertEqual(len(original_state["transcript_lines"]), 12)
            self.assertIn("Alex, please call this number",
                          "\n".join(original_state["transcript_lines"]))
            self.assertEqual(len(generate.call_args_list[-1].args[2]), 10)
            response = client.post("/voice/turn",
                data={"CallSid": sid, "SpeechResult": "No thanks"})
            self.assertIn("Goodbye.", response.get_data(as_text=True))
            self.assertNotIn(sid, main._voice_state)

    def test_plumber_still_closes_at_five_turns(self):
        state = {"tradie": PLUMBER, "from": CALLER, "to": PLUMBER["phone_number"],
                 "history": [], "transcript_lines": [], "turn_count": 5}
        with main.app.test_request_context("/voice/reply"), \
                patch.object(main, "_voice_close") as close:
            main._voice_turn_reply("CA_plumber", state, "Blocked drain", "Please text us.")
            close.assert_called_once()

    def test_handoff_does_not_ask_main_line_caller_to_repeat(self):
        with patch.object(main, "_send_sms") as send:
            main.send_caller_handoff(WB, CALLER)
            body = send.call_args.args[2]
            self.assertIn("anything you'd like to add", body)
            self.assertNotIn("name, business and what you're after", body)
            self.assertNotIn("today", body)
            main.send_caller_handoff(PLUMBER, CALLER)
            self.assertIn("name, suburb, and a brief description", send.call_args.args[2])

    def test_owner_brief_uses_structured_fields_and_keeps_transcript(self):
        response = SimpleNamespace(content=[
            SimpleNamespace(type="tool_use", name="record_discovery_brief",
                            input=BRIEF)])
        fake = SimpleNamespace()
        fake.messages = SimpleNamespace(create=lambda **kwargs: response)
        fake.with_options = lambda **kwargs: fake
        with patch.object(main, "anthropic_client", fake), \
                patch.object(main, "send_to_owner") as send:
            main.send_voice_summary(WB, CALLER, TRANSCRIPT)
            body = send.call_args.args[1]
            for value in BRIEF.values():
                self.assertIn(value, body)
            self.assertIn("Desired outcome:", body)
            self.assertIn("\n".join(TRANSCRIPT), body)
            self.assertIn(CALLER, body)

    def test_summary_failure_still_delivers_raw_call(self):
        fake = SimpleNamespace(with_options=lambda **kwargs: (_ for _ in ()).throw(
            TimeoutError("test timeout")))
        with patch.object(main, "anthropic_client", fake), \
                patch.object(main, "send_to_owner") as send:
            main.send_voice_summary(WB, CALLER, TRANSCRIPT)
            self.assertIn("\n".join(TRANSCRIPT), send.call_args.args[1])
            self.assertIn("unavailable", send.call_args.args[1])

    def test_malformed_summary_cannot_lose_transcript(self):
        for text in ('not json', '[]', '{"contact": {"nested": "not valid"}}'):
            with self.subTest(text=text):
                fake = SimpleNamespace(messages=SimpleNamespace(create=lambda **kwargs:
                    SimpleNamespace(content=[SimpleNamespace(type="text", text=text)])))
                fake.with_options = lambda **kwargs: fake
                with patch.object(main, "anthropic_client", fake), \
                        patch.object(main, "send_to_owner") as send:
                    main.send_voice_summary(WB, CALLER, TRANSCRIPT)
                    self.assertIn("\n".join(TRANSCRIPT), send.call_args.args[1])
                    self.assertIn("unavailable", send.call_args.args[1])

    def test_plumbing_summary_does_not_call_llm(self):
        with patch.object(main, "anthropic_client") as llm, \
                patch.object(main, "send_to_owner") as send:
            main.send_voice_summary(PLUMBER, CALLER, TRANSCRIPT)
            llm.with_options.assert_not_called()
            self.assertEqual(send.call_args.args[1],
                "Voice call summary — Sunshine Plumbing & Gas\n"
                f"From: {CALLER}\n\n" + "\n".join(TRANSCRIPT))

    def test_long_workbench_summary_is_delivered_in_bounded_parts(self):
        lines = ["Customer: " + ("x" * 1900), "Joe: What would help?",
                 "Customer: " + ("y" * 1900)]
        with patch.object(main, "anthropic_client", None), \
                patch.object(main, "send_to_owner") as send:
            main.send_voice_summary(WB, CALLER, lines)
            bodies = [call.args[1] for call in send.call_args_list]
            self.assertGreater(len(bodies), 1)
            self.assertTrue(all(len(body) <= 1500 for body in bodies))
            assembled = "".join(body.split("\n", 1)[1] for body in bodies)
            self.assertIn("\n".join(lines), assembled)

    def test_main_line_retains_discovery_context_only(self):
        rows = [{"timestamp": datetime.now(timezone.utc).isoformat(),
                 "from_number": CALLER, "to_number": WB["phone_number"],
                 "message": f"message {i}", "reply": f"reply {i}"} for i in range(10)]
        tab = SimpleNamespace(get_all_records=lambda: rows)
        with patch.object(main, "_ensure_tab", return_value=tab):
            history = main.get_conversation_history(CALLER, WB["phone_number"])
            self.assertEqual(len(history), 20)
            for row in rows:
                row["to_number"] = PLUMBER["phone_number"]
            history = main.get_conversation_history(CALLER, PLUMBER["phone_number"])
            self.assertEqual(len(history), 2 * main.HISTORY_TURN_LIMIT)

    def test_main_line_sms_brief_after_handoff(self):
        history = [{"role": "user", "content": TRANSCRIPT[0][10:]},
                   {"role": "assistant", "content": "What would you like instead?"}]
        with patch.object(main, "find_tradie", return_value=WB), \
                patch.object(main, "is_opted_out", return_value=False), \
                patch.object(main, "is_muted", return_value=False), \
                patch.object(main, "get_conversation_history", return_value=history), \
                patch.object(main, "log_conversation"), \
                patch.object(main, "generate_reply", return_value="I'll pass that on.\n##END##"), \
                patch.object(main, "send_to_owner") as send, \
                patch.object(main, "Thread") as thread:
            response = main.app.test_client().post("/sms", data={
                "From": CALLER, "To": WB["phone_number"],
                "Body": "Carry details across for review", "MessageSid": "SM_test"})
            self.assertNotIn("##END##", response.get_data(as_text=True))
            send.assert_called_once()
            thread.assert_called_once()
            self.assertIs(thread.call_args.kwargs["target"],
                          main.send_workbench_discovery_summary)
            lines = thread.call_args.kwargs["args"][2]
            self.assertIn("Customer: I'm Alex", "\n".join(lines))
            self.assertIn("Customer: Carry details", "\n".join(lines))
            thread.return_value.start.assert_called_once()

    def test_demo_prompts_match_pre_change_snapshot(self):
        # Filled from fa3b3be before the production change; do not silently rebaseline.
        expected = json.loads(
            Path(__file__).with_name("discovery_demo_hashes.json").read_text())
        for name, tradie in (("au_demo", PLUMBER), ("us_demo", US), ("client", CLIENT)):
            for channel in ("sms", "voice"):
                with self.subTest(line=name, channel=channel):
                    digest = hashlib.sha256(
                        main._build_system_prompt(tradie, channel).encode()).hexdigest()
                    self.assertEqual(digest, expected[f"{name}_{channel}"])


if __name__ == "__main__":
    unittest.main()
