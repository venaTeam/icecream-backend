Kickoff prompt for a fresh session (paste as the first message):

---

Continue the Icecream thin MVP. Read the handoff first:
`/Users/yarin/GitProjects/alerts-bi-namespace/worktrees/icecream-backend-thin/docs/superpowers/handoffs/2026-12-05-thin-mvp-handoff.md`
Its binding rules and your memory apply.

1. Ask me the three open confirmations from the handoff in one message, with your recommendation for each:
   - screen lists without the per-person View check;
   - the unused "No alerts fired" line;
   - fired rules from outside folders never marked Deleted.
2. After I answer, update the plans if needed and show me both plans' task lists for a final OK:
   - backend `worktrees/icecream-backend-thin/docs/superpowers/plans/2026-12-04-thin-mvp-icecream-backend.md`;
   - frontend `worktrees/icecream-frontend-thin/docs/superpowers/plans/2026-12-04-thin-mvp-icecream-frontend.md`.
3. Build with subagent-driven development in the plans' lanes:
   - a fresh implementer per task, then a task review, then a final whole-branch review per repo with one fix wave;
   - frontend Task 1 starts after backend Task 1 is committed.
4. When both branches are clean, ask me before the local merge to main and the demo restart. Then walk me through the result in a headless browser check, and give me a play script for the demo.

Ping me when each task lane lands. No push. Never touch my demo ports or the shared containers for writes. Is the V2 demo on :5181/:8481 still running? Stop it only when I say so, by its PIDs in the handoff.
