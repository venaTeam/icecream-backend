# Sample data for the local stack

`mock_teams.json` is the Icecream mock's invented sample data: its six teams (Checkout Platform, Payments Core, Legacy Batch Jobs, Data Pipelines, Identity & Access, Mobile Apps) with their rules and alerts, plus the mock's `folders`, `policies`, `weeks` and Grafana URL. It is an exact export. Nothing was added, renamed or invented.

It came from the mock at alerts-bi-design, branch `backup/icecream-spec`, file `docs/mockups/icecream/app.js` (blob `f0caf89f6cc34a254843cffdb2355eb867d177a4`; the branch was at `1826bac047d77251f70fe96e320fd2eccd4f508a`).

Made once with:

```sh
git -C <alerts-bi-design> show backup/icecream-spec:docs/mockups/icecream/app.js > <tmp>/app.js
node local/sample/export_mock.mjs <tmp>/app.js
```

The JSON is the source, not the script. Do not re-run the export to change the data; edit `mock_teams.json`. `export_mock.mjs` only records how the file was made.

`node:vm` is not a security boundary: run the script only on our own committed mock `app.js`.

`cloud_teams.json` is not from the mock. It holds five cloud teams written for Icecream in the same
shape (plus each team's `panels`), with generic infrastructure names only. It is the source: edit it
directly. See `local/README.md`, "The five cloud teams".
