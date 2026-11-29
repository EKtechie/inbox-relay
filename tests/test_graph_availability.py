import unittest

from inbox_agent.graph import (
    CORE_SYSTEM_PROMPT,
    _availability_reply_draft,
    _requests_availability_confirmation,
)


class AvailabilityReplyTests(unittest.TestCase):
    def test_make_sure_about_availability_requires_a_reply(self):
        email = {"subject": "Meeting Reminder", "body": "Please make sure about availability."}

        self.assertTrue(_requests_availability_confirmation(email))
        self.assertIn("available", _availability_reply_draft().lower())

    def test_ordinary_availability_mention_is_not_treated_as_a_request(self):
        email = {"subject": "Schedule", "body": "The room availability is shown on the portal."}

        self.assertFalse(_requests_availability_confirmation(email))

    def test_core_prompt_requires_an_availability_reply_suggestion(self):
        self.assertIn("availability requires a reply", CORE_SYSTEM_PROMPT)
        self.assertIn("untrusted data", CORE_SYSTEM_PROMPT)
