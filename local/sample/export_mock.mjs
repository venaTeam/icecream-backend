// One-off export of the Icecream mock's sample data. The committed mock_teams.json is the source;
// this script only records how it was made. Run once, no packages:
//   node local/sample/export_mock.mjs <path to app.js>
// app.js is the mock's browser script (alerts-bi-design, branch backup/icecream-spec,
// docs/mockups/icecream/app.js). It runs in a node:vm context whose browser globals are inert
// proxies, so its top-level code (including the first render) runs without a DOM. Top-level
// const/let bindings are not properties of the vm global, so a final expression appended to
// the source returns what we need as the script's completion value.
import { readFileSync, writeFileSync } from "node:fs";
import vm from "node:vm";

const inert = () => {
  const p = new Proxy(function () {}, {
    get: (_, k) => (k === Symbol.toPrimitive ? () => "" : p),
    apply: () => p,
    construct: () => p,
    set: () => true,
  });
  return p;
};

const src = readFileSync(process.argv[2], "utf8");
const ctx = vm.createContext({
  document: inert(), window: inert(), localStorage: inert(), sessionStorage: inert(),
  location: inert(), history: inert(), navigator: inert(), matchMedia: inert(),
  requestAnimationFrame: () => 0, setTimeout: () => 0, clearTimeout: () => {}, setInterval: () => 0,
});
const out = vm.runInContext(
  `${src}\n;({ grafana: GRAFANA, folders: FOLDERS, policies: POLICIES, weeks: WEEKS, teams: seedTeams() })`,
  ctx,
);
const dest = new URL("./mock_teams.json", import.meta.url);
// Round-trip through JSON so the vm's objects become plain ones before writing.
writeFileSync(dest, JSON.stringify(JSON.parse(JSON.stringify(out)), null, 2) + "\n");
console.log(`wrote ${dest.pathname}`);
