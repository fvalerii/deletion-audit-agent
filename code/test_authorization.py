import unittest

from tools.authorization import classify, make_tool
import state as S
from test_state import make_dataset, make_request
import tempfile

DELETE_TEXTS = [
    "Please delete my account and all personal data.",
    "Je demande la suppression définitive du compte associé à cette adresse e-mail.",
    "Quiero que eliminen mi cuenta y mis datos personales.",
    "Bitte löschen Sie mein Konto und meine Daten.",
    "このメールアドレスに関連するアカウントの完全な削除を依頼します。",
    "请删除我的账户和所有个人信息。",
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
    "アカウントの削除はしないでください。メールアドレスの変更をお願いします。",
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
