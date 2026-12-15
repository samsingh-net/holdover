import unittest

from helpers import ROOT  # noqa: F401
from receipts.classify import classify


class ClassifyTests(unittest.TestCase):
    def test_tasks(self):
        for prompt in ["Add a dark mode toggle", "fix the flaky login test",
                       "Can you rename utils.py to helpers.py?", "please bump the version",
                       "The deploy script fails on Windows, look into it"]:
            with self.subTest(prompt=prompt):
                verdict = classify(prompt)
                self.assertTrue(verdict.is_ask)
                self.assertEqual(verdict.kind, "task")

    def test_questions(self):
        for prompt in ["what does the auth middleware do?", "Why is CI slow?", "is this thread-safe?"]:
            with self.subTest(prompt=prompt):
                verdict = classify(prompt)
                self.assertTrue(verdict.is_ask)
                self.assertEqual(verdict.kind, "question")

    def test_request_phrased_as_question_is_a_task(self):
        self.assertEqual(classify("could you add retries to the uploader?").kind, "task")
        self.assertEqual(classify("Fix the parser?").kind, "task")

    def test_acknowledgements_are_not_asks(self):
        for prompt in ["ok", "Thanks!", "yes", "go", "keep going", "LGTM.", "sounds good"]:
            with self.subTest(prompt=prompt):
                self.assertFalse(classify(prompt).is_ask)

    def test_machine_messages_are_not_asks(self):
        for prompt in [
            "<task-notification><task-id>a1</task-id><status>completed</status></task-notification>",
            '<cross-session-message from-session="abc">please run the tests</cross-session-message>',
            "<scheduled-task name=\"nightly\">check the build</scheduled-task>",
            "<local-command-stdout/>",
        ]:
            with self.subTest(prompt=prompt[:30]):
                self.assertFalse(classify(prompt).is_ask)

    def test_machine_wrapper_followed_by_more_is_still_machine(self):
        text = ("<task-notification><status>completed</status></task-notification>\n"
                "<system-reminder>note</system-reminder> trailing text")
        self.assertFalse(classify(text).is_ask)

    def test_typed_html_is_an_ask(self):
        self.assertTrue(classify("<div>fix the header</div>").is_ask)

    def test_human_text_with_tags_inside_is_still_an_ask(self):
        verdict = classify("Make the <Button> component accept a size prop")
        self.assertTrue(verdict.is_ask)

    def test_pasted_content_collapsed(self):
        prompt = ('<pasted_content id="1">' + "x" * 5000 + '</pasted_content id="1">')
        verdict = classify("Summarize this log and fix the error\n" + prompt)
        self.assertTrue(verdict.is_ask)
        self.assertIn("[pasted", verdict.text)
        self.assertLess(len(verdict.text), 200)

    def test_only_pasted_content_is_still_an_ask(self):
        self.assertTrue(classify('<pasted_content id="1">stack trace</pasted_content id="1">').is_ask)

    def test_overrides(self):
        self.assertFalse(classify("!noask just thinking out loud: add caching?").is_ask)
        verdict = classify("!ask what is our retry policy?")
        self.assertTrue(verdict.is_ask)
        self.assertEqual(verdict.kind, "task")
        self.assertEqual(verdict.text, "what is our retry policy?")

    def test_skip_patterns_and_extra_acks(self):
        self.assertFalse(classify("[bot] nightly report", skip_patterns=[r"^\[bot\]"]).is_ask)
        self.assertFalse(classify("roger", extra_acks=["roger"]).is_ask)
        self.assertTrue(classify("[bot] nightly", skip_patterns=["(unclosed"]).is_ask)

    def test_own_command_and_empty(self):
        self.assertFalse(classify("/receipts stats").is_ask)
        self.assertFalse(classify("   ").is_ask)
        self.assertTrue(classify("/deploy staging").is_ask)


if __name__ == "__main__":
    unittest.main()
