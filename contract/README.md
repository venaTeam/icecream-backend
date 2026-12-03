# Contract files

- `openapi.json`: the API, regenerated with `python -m icecream.contract > contract/openapi.json` on Python 3.12.
- `field-cases.json`: cases both the backend and the frontend run against the 12 fields of the standard (`GET /api/standard`). Each is `{field, value, kind, reason, invalid}`:
  - `kind` and `reason` are what `field_state` answers, for prefilling a form: a wrong value of a field with a default is `default`, with no reason.
  - `invalid` is what `invalid_values` answers, for refusing a write: the reason when the value is not empty and breaks the standard, whether or not the field has a default, else `null`.
  - `value` is `null` or `""` for an empty field.
  - Lengths count code points, as Python's `len` does (the compliance service decides): the frontend must use `[...value].length`, not `value.length`.
- The cases name fields only; the definitions (constraints, defaults, explanations) are the real schema, served by `GET /api/standard`.
