"""Cafeteria policy as Prolog facts and rules (pytholog). The pipeline queries it; wording stays there."""
import pytholog as pl

kb = pl.KnowledgeBase("cafeteria")
kb([
    "staff(teacher)",
    "staff(worker)",
    "visitor(outsider)",
    "pays(student, discounted)",
    "pays(R, staff_price) :- staff(R)",
    "pays(R, full_price) :- visitor(R)",
    "cash_only(R) :- visitor(R)",
])


def _query(goal: str, role: str) -> list:
    # the role is spliced into Prolog source, so only a plain atom gets through
    if not (role.isascii() and role.isalpha() and role.islower()):
        return ["No"]
    return kb.query(pl.Expr(goal.format(role=role)))


def price_tier(role: str) -> str | None:
    """discounted | staff_price | full_price, or None for a role the facts don't know."""
    answer = _query("pays({role}, Tier)", role)[0]
    return answer["Tier"] if isinstance(answer, dict) else None


def cash_only(role: str) -> bool:
    return _query("cash_only({role})", role) == ["Yes"]
