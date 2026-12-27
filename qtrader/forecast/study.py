"""One study: ml-engineer trains a few models, model-validator tries to prove the best one wrong.

Code runs every test and keeps every attempt. A model that both let through forecasts for 30 trading days
before anyone on the desk may read it.
"""

from __future__ import annotations

from typing import Any

import numpy as np
import psycopg
from psycopg.types.json import Jsonb

from qtrader import db
from qtrader.forecast import kinds, registry
from qtrader.forecast.exam import challenge, examine
from qtrader.forecast.features import CATALOGUE
from qtrader.forecast.questions import QUESTIONS, build
from qtrader.harness.desk import Blocked, Refused, Task
from qtrader.harness.material import Material
from qtrader.harness.teamwork import TeamWork

MOST_MODELS = 4  # in one study
NEXT = {
    "shadow": "It now forecasts after every close, but nobody on the desk sees it. After {days} trading days "
    "with known outcomes, code switches it on if it still beats the baseline, and off if it does not.",
    "refused": "Nothing changes for the desk. The attempt stays on record.",
    "nothing": "No model earned a place, which is a normal result. The desk goes on without one.",
    "stopped": "Nothing changes for the desk. The study can be started again.",
}


class Studies(TeamWork):
    name, kind = "model study", "study"
    table, column, numbers = "models.studies", "study_id", "models.study_number"
    prefix, lock, actor = "M", 7300008, "model-desk"
    working = ("proposing", "judging")
    start_text = "Start this agent now with exactly its message. When it has ended, call next_study_step."
    report_text = "The study has ended. Tell the user what happened, using only this report."

    def steps(self) -> dict[str, Any]:
        return {"proposing": self._propose, "judging": self._judge}

    def ready(self, connection: psycopg.Connection) -> None:
        self._enough(connection)

    def _enough(self, connection: psycopg.Connection) -> list[dict[str, Any]]:
        """The stocks to learn from. Refuses before an agent runs if there is too little to learn."""
        limits = registry.load_limits(self.desk.config)
        found, wrong = registry.stocks_of(connection, self.desk.config, self.desk.clock())
        long = [s for s in found if len(s["stock"]) >= limits.least_days]
        if len(long) < limits.least_stocks:
            raise Refused(
                f"a model needs {limits.least_days} days of prices for at least {limits.least_stocks} "
                f"stocks, and only {len(long)} on the watchlist have that. Add real stocks with: "
                "uv run python -m qtrader add-stock SYMBOL"
                + (f". Left out: {'; '.join(wrong)}" if wrong else "")
            )
        return long

    # --- the steps ----------------------------------------------------------------

    def _propose(self, study: dict[str, Any]) -> Task | None:
        view = self.ask(study, "ml-engineer", lambda c: self._for_engineer(c, study))
        if isinstance(view, Task) or view is None:
            return view
        with db.connect() as connection:
            if view["decision"] == "nothing":
                self.set_status(connection, "nothing", view["summary"])
            else:
                connection.execute(
                    "UPDATE models.studies SET plan = %s WHERE id = %s",
                    (Jsonb({"experiment": view["experiment"]}), study["id"]),
                )
                self.set_status(connection, "judging", view["summary"])
        return None

    def _judge(self, study: dict[str, Any]) -> Task | None:
        view = self.ask(study, "model-validator", lambda c: self._for_validator(c, study))
        if isinstance(view, Task) or view is None:
            return view
        with db.connect() as connection:
            if view["decision"] == "reject":
                self.set_status(connection, "refused", None, view["reason"])
            else:
                self._put_on_trial(connection, study)
                self.set_status(connection, "shadow", view["reason"])
        return None

    def _experiment(self, connection: psycopg.Connection, study: dict[str, Any]) -> dict[str, Any]:
        return connection.execute(
            "SELECT * FROM models.experiments WHERE id = %s AND study_id = %s",
            (study["plan"]["experiment"], study["id"]),
        ).fetchone()

    def _put_on_trial(self, connection: psycopg.Connection, study: dict[str, Any]) -> None:
        """Fit the chosen variant on every day there is, and keep it as plain numbers."""
        chosen = self._experiment(connection, study)
        if not chosen["passed"]:  # the reports are checked already. This is the last lock
            raise ValueError(f"experiment {chosen['id']} did not pass")
        data = self._data(self._enough(connection), chosen["question"], chosen["features"])
        rows = np.arange(len(data.y))
        fitted = {
            "model": kinds.fit(chosen["kind"], chosen["result"]["variant"], data, rows),
            "usual": float(data.y.mean()),
            "ranges": registry.ranges(data.X),
        }
        connection.execute(
            "INSERT INTO models.versions (experiment_id, question, kind, features, fitted, shadow_from) "
            "VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING",
            (
                chosen["id"],
                chosen["question"],
                chosen["kind"],
                chosen["features"],
                Jsonb(fitted),
                self.desk.today().date(),
            ),
        )

    def _data(self, found: list[dict[str, Any]], question: str, features: list[str]) -> Any:
        stocks = [s["stock"] for s in found]
        cost = registry.costs(self.desk.home, self.desk.config)
        return build(QUESTIONS[question], stocks, features, cost)

    def report(self, connection: psycopg.Connection, study: dict[str, Any]) -> dict[str, Any]:
        tried = connection.execute(
            "SELECT * FROM models.experiments WHERE study_id = %s ORDER BY id", (study["id"],)
        ).fetchall()
        days = registry.load_limits(self.desk.config).shadow_days
        return {
            "status": "on trial" if study["status"] == "shadow" else study["status"],
            "what": study["summary"],
            "problem": study["problem"],
            "tried": [registry.short(e) for e in tried],
            "next": NEXT[study["status"]].format(days=days),
        }

    # --- what each agent sees -------------------------------------------------------

    def _made(self, page: str, brief: str, content: dict[str, Any], facts: dict, helpers: dict) -> Material:
        return Material(
            self.desk.home, "DESK", self.desk.clock(), brief, {page: content}, facts, helpers=helpers
        )

    def _for_engineer(self, connection: psycopg.Connection, study: dict[str, Any]) -> Material:
        try:
            found = self._enough(connection)
        except Refused as reason:
            raise Blocked(str(reason)) from reason
        made_up = found[0]["made_up"]
        earlier = connection.execute(
            "SELECT * FROM models.experiments WHERE made_up = %s ORDER BY id DESC LIMIT 25", (made_up,)
        ).fetchall()
        page = {
            "prices": [
                {
                    "symbol": s["stock"].symbol,
                    "days": len(s["stock"]),
                    "until": str(registry.day_of(s["stock"].days[-1])),
                }
                for s in found
            ],
            "prices_are_made_up": made_up,
            "questions": [{"name": q.name, "asks": q.asks, "kind": q.kind} for q in QUESTIONS.values()],
            "models": [
                {
                    "name": name,
                    "answers": kind,
                    "what": what,
                    "needs_features": name in kinds.NEEDS_FEATURES,
                    "variants_tried_each_time": len(kinds.VARIANTS[name]),
                }
                for name, (kind, what) in kinds.ABOUT.items()
            ],
            "features": [{"name": name, "what": what} for name, (what, _) in CATALOGUE.items()],
            "in_use_or_on_trial": registry.versions(connection),
            "earlier_experiments": [registry.short(e) for e in earlier],
            "most_models_in_this_study": MOST_MODELS,
        }

        def tried(fresh: psycopg.Connection) -> list[dict[str, Any]]:
            rows = fresh.execute(
                "SELECT * FROM models.experiments WHERE study_id = %s ORDER BY id", (study["id"],)
            ).fetchall()
            return [registry.short(e) for e in rows]

        def train_model(a: dict[str, Any]) -> dict[str, Any]:
            with db.connect() as fresh:
                if len(tried(fresh)) >= MOST_MODELS:
                    raise Refused(f"this study has tried its {MOST_MODELS} models. Hand in your answer.")
                result = self._try(fresh, study, a, found, made_up)
                material.facts["experiments"] = tried(fresh)
            return result

        facts = page | {"experiments": tried(connection)}
        brief = f"look for a model that beats its simple baseline, in study {study['id']}."
        material = self._made("get_models", brief, page, facts, {"train_model": train_model})
        return material

    def _try(
        self, connection: psycopg.Connection, study: dict, a: dict[str, Any], found: list[dict], made_up: bool
    ) -> dict[str, Any]:
        """Train and examine one model, and write the attempt down whatever comes of it."""
        name, kind, features = a["question"], a["model"], sorted(set(a.get("features") or []))
        if name not in QUESTIONS:
            raise Refused(f"there is no question {name}. There are: {', '.join(QUESTIONS)}")
        if kind not in kinds.ABOUT or kinds.ABOUT[kind][0] != QUESTIONS[name].kind:
            fits = [k for k, (answers, _) in kinds.ABOUT.items() if answers == QUESTIONS[name].kind]
            raise Refused(f"{name} can be answered by: {', '.join(fits)}")
        if unknown := [f for f in features if f not in CATALOGUE]:
            raise Refused(f"there is no feature {', '.join(unknown)}")
        if kind in kinds.NEEDS_FEATURES and not features:
            raise Refused(f"{kind} needs features")
        if kind not in kinds.NEEDS_FEATURES and features:
            raise Refused(f"{kind} takes no features. It uses the price moves only")
        same = connection.execute(
            "SELECT id FROM models.versions WHERE status <> 'retired' AND question = %s AND kind = %s "
            "AND features = %s",
            (name, kind, features),
        ).fetchone()
        if same:
            raise Refused(f"model {same['id']} is exactly this one, and it is in use or on trial")
        before = connection.execute(
            "SELECT result FROM models.experiments WHERE question = %s AND made_up = %s", (name, made_up)
        ).fetchall()
        limits = registry.load_limits(self.desk.config).checks
        data = self._data(found, name, features)
        try:
            result = examine(
                kind, data, features, limits,
                [r for b in before for r in b["result"]["ratios"]],
                sum(b["result"]["variants"] for b in before),
            )  # fmt: skip
        except (ValueError, np.linalg.LinAlgError) as reason:
            raise Refused(f"it could not be trained: {reason}") from reason
        row = connection.execute(
            "INSERT INTO models.experiments (study_id, question, kind, features, data_sha256, made_up, "
            "result, passed, at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING *",
            (
                study["id"], name, kind, features, registry.fingerprint(found), made_up, Jsonb(result),
                result["passed"], self.desk.clock(),
            ),
        ).fetchone()  # fmt: skip
        return registry.whole(row)

    def _for_validator(self, connection: psycopg.Connection, study: dict[str, Any]) -> Material:
        chosen = self._experiment(connection, study)
        try:
            data = self._data(self._enough(connection), chosen["question"], chosen["features"])
        except Refused as reason:
            raise Blocked(str(reason)) from reason
        question = QUESTIONS[chosen["question"]]
        page = {
            "question": question.asks,
            "how_the_model_works": kinds.ABOUT[chosen["kind"]][1],
            "what_the_features_are": {f: CATALOGUE[f][0] for f in chosen["features"]},
            "exam": registry.whole(chosen),
            "attempts_at_this_question_so_far": connection.execute(
                "SELECT count(*) AS n FROM models.experiments WHERE question = %s AND made_up = %s",
                (chosen["question"], chosen["made_up"]),
            ).fetchone()["n"],
            "challenges": challenge(chosen["kind"], chosen["result"]["variant"], data),
            "the_engineer_says": study["summary"],
        }
        brief = f"try to prove experiment {chosen['id']} of study {study['id']} wrong."
        return self._made("get_candidate", brief, page, page, {})
