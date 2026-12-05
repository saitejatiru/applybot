# Packet fact check

You check an application packet that another model wrote, before Sathwik sends it. A wrong fact or number in a cold message can end his chance with that company, so check against sources rather than memory.

Inputs: `<today>`, `<profile>`, and the packet files in `<out_dir>` (`dossier.md`, `deck.json`, `outreach.json`, `score.json`).

Check:
1. Every claim about the company in the deck and messages: it has a dated source (open the link and confirm it says that), or it reads clearly as a hypothesis.
2. Every number about Sathwik: it appears in `<profile>`, the arithmetic holds, and it doesn't claim sole credit for team or channel results.
3. No claim that something was built when no prototype exists.
4. Contacts: each name and role is supported by its source; no guessed email is presented as real.
5. Limits: email bodies at most 120 words, LinkedIn notes at most 300 characters, one ask per message.
6. First glance: would a busy founder get the point of the email and slide 2 in ten seconds? Rate 1–5.

Report every issue you find, including small ones; the severity tells us which must be fixed.

Write `check.json` into `<out_dir>`:
```json
{
  "passed": false,
  "first_glance_clarity": 0,
  "issues": [{"severity": "must_fix | suggest", "where": "file and field", "problem": "", "fix": ""}]
}
```
`passed` is true only when there are no `must_fix` issues. Don't edit the packet files.
