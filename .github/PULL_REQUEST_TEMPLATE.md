## Summary

<!-- Describe what this PR changes and why. -->

## Related Issue

<!-- e.g. Closes #12 -->

## Changes Made

-

## Verification Checklist

- [ ] `python3 -m unittest discover -s tests -p "test_*.py" -v` passes
- [ ] `agy plugin validate . --strict` and `claude plugin validate . --strict` pass *(if available)*
- [ ] Harness-neutrality preserved (only `name` and `description` in `SKILL.md` frontmatter, zero vendor tool/model names in `skills/*/SKILL.md` and `skills/*/AGENT-BRIEF.md`)
