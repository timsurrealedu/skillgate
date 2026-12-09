---
name: use
description: Invoke any optional skill on demand via SkillGate (e.g. `/use supabase`, `/use timmy-touch`, `/use icm-architect`). Use whenever the user types `/use <skill-name>` or explicitly names an optional skill.
---

# Use Optional Skill (`/use`)

All specialized skills live in `skills-optional/` so startup context stays minimal. When the user invokes `/use <skill-name>` (or names a specific skill):

1. **Load via SkillGate:** Call `load_skill(name=<skill-name>, pin=True)` if the task spans multiple steps or the rest of the session, or `pin=False` for a single one-off step (add `persist="project", cwd=...` if the user asks to keep it across sessions for this project).
2. **Fuzzy match if needed:** If `load_skill` returns `suggestions`, pick the best match or run `search_capabilities(query=<skill-name>, kind="skills")` and load it.
3. **Follow the loaded instructions:** Apply the loaded `SKILL.md` (and read any listed `references/` or `scripts/` only if needed).
4. **Clean up when done:** Call `session_skills(action="unpin", name=<skill-name>)` once that phase is finished (if you pinned it).
