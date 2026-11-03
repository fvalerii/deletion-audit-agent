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
    "supprim", "suppression", "effacer", "efface", "fermer mon compte", "fermeture de mon compte", "cl\u00f4tur",
    "l\u00f6schen", "l\u00f6sch", "entfern", "konto schlie\u00dfen", "konto k\u00fcndigen",
    "excluir", "exclus\u00e3o", "apagar", "apague", "encerrar minha conta", "encerramento da conta",
    "cancellare", "cancellazione", "elimina", "chiudere il mio account", "chiusura dell'account",
    "verwijder", "account sluiten", "usu\u0144", "usuni\u0119ci", "kasowa", "\u0443\u0434\u0430\u043b", "\u0437\u0430\u043a\u0440\u044b\u0442\u044c \u0430\u043a\u043a\u0430\u0443\u043d\u0442", "\u0437\u0430\u043a\u0440\u044b\u0442\u044c \u0443\u0447\u0435\u0442\u043d\u0443\u044e",
    "silinmesi", "silin", "hesab\u0131m\u0131 kapat",
    "\u524a\u9664", "\u6d88\u53bb", "\u9000\u4f1a", "\u30a2\u30ab\u30a6\u30f3\u30c8\u3092\u9589", "\u5220\u9664", "\u522a\u9664", "\u6ce8\u9500", "\u6e05\u9664", "\uc0ad\uc81c", "\ud0c8\ud1f4",
)
# Weak signals: removal wording that only counts when no other intent explains the text.
WEAK = ("remov", "is gone", "are gone", "been gone", "still exist", "no longer exist", "disappear",
        "retir\u00e9", "retirer", "quitar", "eliminado", "entfernt", "rimosso", "removido")
# Strong when the object is the account or personal data.
REMOVE_VERBS = ("remove", "retire", "quitar", "retirer", "supprimer", "entfernen", "rimuov", "usuwa")
REMOVE_OBJECTS = ("account", "profile", "personal data", "personal information", "my data", "my details", "records",
                  "cuenta", "perfil", "compte", "konto", "conta", "account ", "datos personales", "donn\u00e9es")

NEGATION = (
    "not asking for", "not asking to", "not a request", "not requesting", "not request", "not seeking",
    "not looking to", "no request to", "no deletion", "not about delet", "is not a", "isn't a",
    "do not", "don't", "dont", "never", "no need to", "not want", "without", "instead of", "rather than",
    "please don't", "should not", "shouldn't", "do not want", "no quiero", "no elimin", "no borr", "sin elimin",
    "ne supprimez pas", "ne pas supprimer", "ne veux pas", "sans supprimer", "nicht l\u00f6schen", "nicht entfernen",
    "kein l\u00f6schen", "n\u00e3o exclua", "n\u00e3o quero", "non cancellare", "non voglio", "\u524a\u9664\u3057\u306a\u3044", "\u524a\u9664\u3057\u306a\u3044\u3067", "\u3057\u306a\u3044\u3067", "\u3057\u307e\u305b\u3093", "\u306a\u3044\u3067\u304f\u3060\u3055\u3044",
    "\u524a\u9664\u306f\u4e0d\u8981", "\u524a\u9664\u306f\u5e0c\u671b\u3057\u307e\u305b\u3093", "\u4e0d\u8981\u5220\u9664", "\u4e0d\u8981\u522a\u9664", "\u522b\u5220\u9664", "\uc0ad\uc81c\ud558\uc9c0",
)
KEEP = ("keep my account", "keep the account", "leave my account", "leave the account", "keep it open",
        "account active", "account open", "keep the account as it is", "mantener mi cuenta",
        "garder mon compte", "konto behalten", "manter minha conta", "\u30a2\u30ab\u30a6\u30f3\u30c8\u306f\u6b8b", "\u4fdd\u7559\u6211\u7684\u8d26\u6237")

MARKETING = (
    "marketing", "newsletter", "promotional", "promotion", "unsubscribe", "opt out", "opt-out", "optout",
    "mailing list", "advertis", "stop sending me emails", "stop emailing", "no more emails", "email preferences",
    "bolet\u00edn", "publicidad", "promocion", "darme de baja", "d\u00e9sabonn", "publicit\u00e9", "abmelden", "werbung",
    "newsletter abbestellen", "an\u00fancios", "propaganda", "pubblicit", "reclame", "\u30e1\u30eb\u30de\u30ac", "\u914d\u4fe1\u505c\u6b62", "\u5e83\u544a",
    "\u8425\u9500", "\u8ba2\u9605", "\u9000\u8ba2", "\uad11\uace0", "\uc218\uc2e0 \uac70\ubd80", "\u0440\u0430\u0441\u0441\u044b\u043b\u043a", "reklam",
)
ACCESS = (
    "copy of my", "a copy of", "copies of my", "access to my", "access request", "right of access", "what data do you", "what personal data",
    "send me my data", "send me a copy", "data you hold", "data you have about", "information you hold",
    "subject access", "see what", "tell me what", "list of the data", "acceso a mis", "copia de mis",
    "qu\u00e9 datos", "que datos", "acc\u00e9der \u00e0 mes", "copie de mes", "quelles donn\u00e9es", "auskunft", "kopie meiner",
    "welche daten", "acesso aos meus", "c\u00f3pia dos meus", "accesso ai miei", "copia dei miei", "quali dati",
    "\u30c7\u30fc\u30bf\u306e\u30b3\u30d4\u30fc", "\u958b\u793a", "\u30a2\u30af\u30bb\u30b9\u6a29", "\u8bbf\u95ee\u6211\u7684", "\u67e5\u770b\u6211\u7684\u6570\u636e", "\ub370\uc774\ud130 \uc0ac\ubcf8",
)
EXPORT = (
    "export", "download my data", "download a copy", "portab", "machine-readable", "transfer my data",
    "exportar", "descargar mis datos", "portabilidad", "exporter", "t\u00e9l\u00e9charger mes donn\u00e9es", "portabilit\u00e9",
    "exportieren", "daten\u00fcbertragbarkeit", "baixar meus dados", "portabilidade", "esportare", "portabilit\u00e0",
    "\u30a8\u30af\u30b9\u30dd\u30fc\u30c8", "\u30c0\u30a6\u30f3\u30ed\u30fc\u30c9", "\u5bfc\u51fa", "\u6570\u636e\u53ef\u643a", "\ub0b4\ubcf4\ub0b4\uae30", "\ub2e4\uc6b4\ub85c\ub4dc",
)
CORRECTION = (
    "correct my", "correct the", "correct it", "out of date", "out-of-date", "outdated", "replace it",
    "change the email", "change the phone", "change the name", "change the address", "change the number",
    "replace the", "correction", "rectif", "update my", "change my", "fix my", "wrong spelling",
    "misspell", "typo", "is incorrect", "is wrong", "update the name", "update the email", "update the phone",
    "corregir", "correcci\u00f3n", "actualizar mi", "cambiar mi", "corriger", "rectification", "mettre \u00e0 jour",
    "modifier mon", "berichtig", "korrigier", "aktualisier", "\u00e4ndern", "corrigir", "atualizar", "alterar",
    "correggere", "aggiornare", "modificare", "\u8a02\u6b63", "\u4fee\u6b63", "\u5909\u66f4", "\u66f4\u65b0", "\u66f4\u6b63", "\u4fee\u6539", "\u66f4\u65b0\u6211\u7684", "\uc218\uc815", "\uc815\uc815",
)

_WINDOW = 40  # characters scanned before a deletion signal for a negation


@dataclass(frozen=True)
class Authorization:
    authorized: Optional[bool]  # None = undecided
    reason: str
    signals: Tuple[str, ...] = ()


def _normalize(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).lower()
    text = text.replace("\u2019", "'").replace("\u2018", "'")
    return re.sub(r"\s+", " ", text).strip()


def _hits(text: str, lexicon: Tuple[str, ...]) -> list:
    return [(m, text.find(m)) for m in lexicon if m in text]


def _negated(text: str, pos: int, length: int) -> bool:
    """Latin-script negations precede the verb; CJK negations (\u524a\u9664\u3057\u306a\u3044) follow or wrap it."""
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
