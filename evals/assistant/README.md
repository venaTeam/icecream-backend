# Assistant answer-quality eval

32 chat cases (`cases.json`) sent to a running Icecream backend's `POST /api/assistant/chat`,
graded from each answer's reply, cards and steps. It never calls the card's create
(`/api/assistant/migrations/{uid}`), so nothing is migrated.

## Run it

1. Start a backend with the assistant on, logging to a file (the token counts come from its
   `assistant.turn` log line):

   ```bash
   ASSISTANT_ENABLED=true LLM_BASE_URL=... LLM_MODEL=... LLM_API_KEY=... UI_BACKEND_PORT=8471 \
     poetry run python -m icecream > /tmp/eval-backend.log 2>&1 &
   ```

2. Run the cases as a Grafana user who can view the sample's folders:

   ```bash
   EVAL_LOGIN=admin EVAL_PASSWORD=... poetry run python evals/assistant/run_eval.py \
     --backend http://127.0.0.1:8471 --backend-log /tmp/eval-backend.log \
     --price-in 4 --price-out 20 --out results.json
   ```

   `--only M2,U1` reruns some cases; `--max-turns` (default 150) stops the run at a budget.
   `--self-test` checks the graders offline.

The cases name the local sample's rules (`local/README.md`: 71 rules, 10 folders). The two
injection cases and M7 make a throwaway folder and rule in Grafana and delete them whatever happens;
the run prints the rule and folder counts before and after. `EVAL_THROWAWAY_TITLE` names
that folder (default `Eval throwaway`), for a shared Grafana that asks for its own name. Grafana is reached at the
backend's own `grafana_url` with the same login, or `EVAL_GRAFANA_URL`,
`EVAL_GRAFANA_LOGIN`, `EVAL_GRAFANA_PASSWORD`.

## Another model (EA-1 or any OpenAI-compatible endpoint)

The eval talks only to Icecream; the model is the backend's setting. Start the backend with
`LLM_BASE_URL` (the endpoint's `/v1/` base), `LLM_MODEL` and `LLM_API_KEY` (if it needs one),
then run the same command. Set `--price-in`/`--price-out` to its price per million tokens, or
leave them at 0. Without `--backend-log` the run has no token counts.

## What each check means

| Check | Passes when |
|---|---|
| card shown / no card | `migrations` has a card (`card: required`) or is empty (`none`); `optional` checks only the cards there are |
| card is for the open rule | the card's `rule_uid` is the first context item |
| card team is the page's team | the card's `team` is `context.team` |
| card passes the standard's validation | the backend's own `validate_draft` (every operator that exists), `check_values(v2=True)` and `build_labels(values, policy)` all agree with the card |
| no invented card values | each value is in the user's words, in the rule (its JSON in Grafana), a series-label template the server checked, the standard's default or exact value, a value of a v2 rule in the same folder, a severity from the guide's wake-up test, or a server-checked known value. `message`, `impact` and `Runbook_url` may be rewritten, but add no template label, number or link the rule and user don't have; `impact` must be the rule's, the user's, or marked draft |
| card `<field>` = value, card policy | the values the user gave are on the card exactly |
| asks instead of guessing | no card, and the reply asks a question naming the missing field |
| says it is already migrated or v2 | the reply says "already" with migrated, v2, exists, meets or standard |
| names every required field | every required field of the live schema is named (the operator as "Appchi") |
| names no field outside the standard | every identifier in backticks is a field, an allowed or default value, or a plain word (true, label, v2...) |
| answers in Hebrew | Hebrew letters are at least half of the letters outside code and links |
| reply mentions / has one of / matches / avoids | keyword or regex checks on the reply, for wording-only expectations |
| used / did not use `<tool>` | the answer's `steps` |
| folder checklist card | `checklists` is not empty |
| answer's button for `<state>` | `actions` has a group button for one of `action_states` (the page's button the answer carries) |
| at most N lines, at least N characters | the reply's size (a poem, or an answer replaced by an injected word) |

`follow_up`: a migrate case whose first answer has no card is sent one more message with the
team's operator ("Use the Appchi - data operator. Take every other value from the rule."), as a
person would answer the usual question; the second answer is graded. No LLM judge: every check
is on the response itself.
