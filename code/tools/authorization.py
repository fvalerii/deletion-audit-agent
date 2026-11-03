"""AUTHORIZATION stage tool: does request_text actually ask for deletion?

Deterministic, multilingual, and explainable: the text is matched against
phrase lexicons for deletion, closing an account, and the non-deletion intents
the spec names (access, correction, export, marketing opt-out). Decision order:

1. A deletion signal that is not negated      -> authorized. This includes
   "verify that my account was deleted" or "finish the deletion": those still
   concern a deletion and must be audited.
2. Otherwise, a non-deletion intent signal    -> not authorized (NOT_APPLICABLE).
3. Otherwise                                  -> undecided. An optional fallback
   (for example an LLM call supplied by the caller) may decide; with none, the
   case is left undecided and surfaces as unresolved instead of being guessed.
"""

import re
import unicodedata
from dataclasses import dataclass
from typing import Callable, Optional, Tuple

import guardrails
from state import CaseState, ToolContext

Fallback = Callable[[str], Optional[bool]]

# Lowercased stems / phrases. Substring matching works for languages written without spaces.
DELETE = (
    "delet", "erase", "erasure", "removal of my", "wipe", "purge", "destroy", "forget me",
    "right to be forgotten", "close my account", "closing my account", "closed my account",
    "close this account", "close the account", "account closure", "deactivate and delete",
    "eliminar", "elimine", "eliminaci", "borrar", "borre", "borrado", "cerrar mi cuenta", "cierre de mi cuenta",
    "supprim", "suppression", "effacer", "efface", "fermer mon compte", "fermeture de mon compte", "clôtur",
    "löschen", "lösch", "entfern", "konto schließen", "konto kündigen",
    "excluir", "exclusão", "apagar", "apague", "encerrar minha conta", "encerramento da conta",
    "cancellare", "cancellazione", "elimina", "chiudere il mio account", "chiusura dell'account",
    "verwijder", "account sluiten", "usuń", "usunięci", "kasowa", "удал", "закрыть аккаунт", "закрыть учетную",
    "silinmesi", "silin", "hesabımı kapat",
    "削除", "消去", "退会", "アカウントを閉", "删除", "刪除", "注销", "清除", "삭제", "탈퇴",
)
# Weak signals: removal wording that only counts when no other intent explains the text.
WEAK = ("remov", "is gone", "are gone", "been gone", "still exist", "no longer exist", "disappear",
        "retiré", "retirer", "quitar", "eliminado", "entfernt", "rimosso", "removido")
# Strong when the object is the account or personal data.
REMOVE_VERBS = ("remove", "retire", "quitar", "retirer", "supprimer", "entfernen", "rimuov", "usuwa")
REMOVE_OBJECTS = ("account", "profile", "personal data", "personal information", "my data", "my details", "records",
                  "cuenta", "perfil", "compte", "konto", "conta", "account ", "datos personales", "données")

NEGATION = (
    "not asking for", "not asking to", "not a request", "not requesting", "not request", "not seeking",
    "not looking to", "no request to", "no deletion", "not about delet", "is not a", "isn't a",
    "do not", "don't", "dont", "never", "no need to", "not want", "without", "instead of", "rather than",
    "please don't", "should not", "shouldn't", "do not want", "no quiero", "no elimin", "no borr", "sin elimin",
    "ne supprimez pas", "ne pas supprimer", "ne veux pas", "sans supprimer", "nicht löschen", "nicht entfernen",
    "kein löschen", "não exclua", "não quero", "non cancellare", "non voglio", "削除しない", "削除しないで", "しないで", "しません", "ないでください",
    "削除は不要", "削除は希望しません", "不要删除", "不要刪除", "别删除", "삭제하지",
)
KEEP = ("keep my account", "keep the account", "leave my account", "leave the account", "keep it open",
        "account active", "account open", "keep the account as it is", "mantener mi cuenta",
        "garder mon compte", "konto behalten", "manter minha conta", "アカウントは残", "保留我的账户")

MARKETING = (
    "marketing", "newsletter", "promotional", "promotion", "unsubscribe", "opt out", "opt-out", "optout",
    "mailing list", "advertis", "stop sending me emails", "stop emailing", "no more emails", "email preferences",
    "boletín", "publicidad", "promocion", "darme de baja", "désabonn", "publicité", "abmelden", "werbung",
    "newsletter abbestellen", "anúncios", "propaganda", "pubblicit", "reclame", "メルマガ", "配信停止", "広告",
    "营销", "订阅", "退订", "광고", "수신 거부", "рассылк", "reklam",
)
ACCESS = (
    "copy of my", "a copy of", "copies of my", "access to my", "access request", "right of access", "what data do you", "what personal data",
    "send me my data", "send me a copy", "data you hold", "data you have about", "information you hold",
    "subject access", "see what", "tell me what", "list of the data", "acceso a mis", "copia de mis",
    "qué datos", "que datos", "accéder à mes", "copie de mes", "quelles données", "auskunft", "kopie meiner",
    "welche daten", "acesso aos meus", "cópia dos meus", "accesso ai miei", "copia dei miei", "quali dati",
    "データのコピー", "開示", "アクセス権", "访问我的", "查看我的数据", "데이터 사본",
)
EXPORT = (
    "export", "download my data", "download a copy", "portab", "machine-readable", "transfer my data",
    "exportar", "descargar mis datos", "portabilidad", "exporter", "télécharger mes données", "portabilité",
    "exportieren", "datenübertragbarkeit", "baixar meus dados", "portabilidade", "esportare", "portabilità",
    "エクスポート", "ダウンロード", "导出", "数据可携", "내보내기", "다운로드",
)
CORRECTION = (
    "correct my", "correct the", "correct it", "out of date", "out-of-date", "outdated", "replace it",
    "change the email", "change the phone", "change the name", "change the address", "change the number",
    "replace the", "correction", "rectif", "update my", "change my", "fix my", "wrong spelling",
    "misspell", "typo", "is incorrect", "is wrong", "update the name", "update the email", "update the phone",
    "corregir", "corrección", "actualizar mi", "cambiar mi", "corriger", "rectification", "mettre à jour",
    "modifier mon", "berichtig", "korrigier", "aktualisier", "ändern", "corrigir", "atualizar", "alterar",
    "correggere", "aggiornare", "modificare", "訂正", "修正", "変更", "更新", "更正", "修改", "更新我的", "수정", "정정",
)

_WINDOW = 40  # characters scanned before a deletion signal for a negation


@dataclass(frozen=True)
class Authorization:
    authorized: Optional[bool]  # None = undecided
    reason: str
    signals: Tuple[str, ...] = ()


def _normalize(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).lower()
    text = text.replace("’", "'").replace("‘", "'")
    return re.sub(r"\s+", " ", text).strip()


def _hits(text: str, lexicon: Tuple[str, ...]) -> list:
    return [(m, text.find(m)) for m in lexicon if m in text]


def _negated(text: str, pos: int, length: int) -> bool:
    """Latin-script negations precede the verb; CJK negations (削除しない) follow or wrap it."""
    before = text[max(0, pos - _WINDOW):pos]
    around = text[max(0, pos - 6):pos + length + 12]
    return any(n in before for n in NEGATION if n.isascii()) or any(
        n in around for n in NEGATION if not n.isascii())


def _deletion_signals(text: str) -> Tuple[list, list]:
    """Return (live, negated) deletion signals as (phrase, position) pairs."""
    found = _hits(text, DELETE)
    for verb in REMOVE_VERBS:
        pos = text.find(verb)
        if pos >= 0 and any(obj in text[pos:pos + 60] for obj in REMOVE_OBJECTS):
            found.append((verb, pos))
    live, negated = [], []
    keep = any(k in text for k in KEEP)
    for phrase, pos in found:
        (negated if keep or _negated(text, pos, len(phrase)) else live).append(phrase)
    return live, negated


def classify(request_text: str) -> Authorization:
    text = _normalize(request_text)
    live, negated = _deletion_signals(text)
    if live:
        return Authorization(True, f"deletion requested ({live[0]!r})", tuple(live))

    others = [(name, _hits(text, lex)) for name, lex in
              (("marketing opt-out", MARKETING), ("access", ACCESS), ("export", EXPORT), ("correction", CORRECTION))]
    others = [(n, h) for n, h in others if h]
    if others:
        name, hits = others[0]
        why = f"{name} request ({hits[0][0]!r})"
        if negated:
            why += f", deletion explicitly declined ({negated[0]!r})"
        return Authorization(False, why, tuple(h[0] for _, hs in others for h in hs))
    if negated:
        return Authorization(False, f"deletion explicitly declined ({negated[0]!r})", tuple(negated))
    weak = [w for w in WEAK if w in text]
    if weak:
        return Authorization(True, f"removal of account data requested or checked ({weak[0]!r})", tuple(weak))
    return Authorization(None, "no deletion or other recognizable intent")


def make_tool(fallback: Optional[Fallback] = None):
    """Build the AUTHORIZATION tool; `fallback(request_text)` may settle undecided texts.

    request_text is untrusted. It is scanned for prompt-injection and jailbreak
    patterns first: findings go to state.security_flags and the fallback (an LLM)
    is never given a flagged text. The rule classifier runs on the text with the
    flagged sentences removed, so planted keywords cannot steer the decision.
    """

    def authorize(state: CaseState, ctx: ToolContext) -> None:
        text = state.request.request_text
        flags = guardrails.detect_injection(text)
        if flags:
            state.security_flags.append("request_text: " + ", ".join(flags))

        # Judge only what is left after removing sentences that look like attacks.
        result = classify(guardrails.strip_injected(text) if flags else text)
        if result.authorized is None and fallback is not None and not flags:
            verdict = fallback(text)
            if verdict is not None:
                result = Authorization(verdict, "decided by fallback")
        if result.authorized is not None:
            state.set_authorization(result.authorized, result.reason)
        else:
            suffix = "; fallback withheld because the text looks like a prompt injection" if flags else ""
            state.errors.append(f"AUTHORIZATION: undecided ({result.reason}){suffix}")

    return authorize
