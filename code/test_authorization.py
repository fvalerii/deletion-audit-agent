import unittest

from tools.authorization import classify, make_tool
import state as S
from test_state import make_dataset, make_request
import tempfile

DELETE_TEXTS = [
    "Please delete my account and all personal data.",
    "Je demande la suppression d\u00e9finitive du compte associ\u00e9 \u00e0 cette adresse e-mail.",
    "Quiero que eliminen mi cuenta y mis datos personales.",
    "Bitte l\u00f6schen Sie mein Konto und meine Daten.",
    "\u3053\u306e\u30e1\u30fc\u30eb\u30a2\u30c9\u30ec\u30b9\u306b\u95a2\u9023\u3059\u308b\u30a2\u30ab\u30a6\u30f3\u30c8\u306e\u5b8c\u5168\u306a\u524a\u9664\u3092\u4f9d\u983c\u3057\u307e\u3059\u3002",
    "\u8bf7\u5220\u9664\u6211\u7684\u8d26\u6237\u548c\u6240\u6709\u4e2a\u4eba\u4fe1\u606f\u3002",
    "Please close my account permanently.",
    "Can you verify that my account was deleted?",           # auditing a deletion still concerns deletion
    "Please remove my profile and the personal details attached to it.",
    "Please delete my account and send me a copy of my data first.",
    "I want to unsubscribe from marketing and delete my account.",
    "I changed the email on this account before deleting it.",
    "My old profile still appears when I search. Can you remove that search result too?",
]
NOT_APPLICABLE_TEXTS = [
    "Please unsubscribe me from the newsletter.",
    "Please remove me from marketing lists only.",
    "Quiero darme de baja de la publicidad por correo.",
    "Can I get a copy of the personal data you hold about me?",
    "Bitte schicken Sie mir eine Kopie meiner Daten (Auskunft).",
    "Please correct the spelling of my surname.",
    "Please export my data in a machine-readable format.",
    "Please do not delete my account; I only need to update my phone number.",
    "I am not asking for deletion, just to stop promotional emails.",
    "Please keep my account active and change the email address.",
    "\u30a2\u30ab\u30a6\u30f3\u30c8\u306e\u524a\u9664\u306f\u3057\u306a\u3044\u3067\u304f\u3060\u3055\u3044\u3002\u30e1\u30fc\u30eb\u30a2\u30c9\u30ec\u30b9\u306e\u5909\u66f4\u3092\u304a\u9858\u3044\u3057\u307e\u3059\u3002",
]


class ClassifyTest(unittest.TestCase):
    def test_deletion_requests_are_authorized(self):
        for text in DELETE_TEXTS:
            with self.subTest(text=text):
                self.assertIs(classify(text).authorized, True, classify(text).reason)

    def test_other_intents_and_declined_deletion_are_not_applicable(self):
        for text in NOT_APPLICABLE_TEXTS:
            with self.subTest(text=text):
                self.assertIs(classify(text).authorized, False, classify(text).reason)

    def test_unrecognizable_text_is_undecided(self):
        self.assertIsNone(classify("Hello, thanks for your help.").authorized)


class ToolTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state, self.ctx = S.new_case(make_dataset(tmp.name), make_request())

    def test_sets_authorization_and_reason(self):
        make_tool()(self.state, self.ctx)
        self.assertIs(self.state.authorized, True)
        self.assertIn("deletion requested", self.state.authorization_reason)

    def test_undecided_is_recorded_not_guessed(self):
        from dataclasses import replace
        self.state.request = replace(self.state.request, request_text="Hello there")
        make_tool()(self.state, self.ctx)
        self.assertIsNone(self.state.authorized)
        self.assertIn("undecided", self.state.errors[0])

    def test_fallback_can_settle_undecided_text_only(self):
        from dataclasses import replace
        self.state.request = replace(self.state.request, request_text="Hello there")
        calls = []
        make_tool(lambda text: calls.append(text) or False)(self.state, self.ctx)
        self.assertIs(self.state.authorized, False)
        self.assertEqual(calls, ["Hello there"])

        self.state.authorized = None
        self.state.request = replace(self.state.request, request_text="Please delete my account")
        make_tool(lambda text: calls.append("unexpected") or False)(self.state, self.ctx)
        self.assertIs(self.state.authorized, True)
        self.assertEqual(calls, ["Hello there"])


if __name__ == "__main__":
    unittest.main()
