# Start here

Start here for any session maintaining `omlx-uplift`. This public repo holds no
machine-specific details (hosts, paths, or live board settings) - check your
local agent notes or skills for those. If your notes disagree with what you
find on the machine, say so and ask before relying on either.

## 1. Read

1. `docs/HANDOFF.md`: current state, open work, hazards (never drop them), and pitfalls.
2. `docs/DECISIONS.md`: owner decisions. To change one, add a new row; never edit an
   old row silently.
3. `tickets/in/`: open items the owner wants kept. `tickets/out/`: started but unfinished work.
4. For the area you touch: `README.md` (user view), `docs/patches.md`,
   `docs/dev-builds.md`, `docs/development.md` (test commands),
   `curated_patches/README.md`, and any `<patch>.md` notes next to a curated patch.

## 2. Choose the work

1. Finish any open ticket in `tickets/out/` first.
2. Work on the owner's request for this session. If you cannot finish it now, write a
   ticket in `tickets/in/` (see `tickets/README.md` for the format).
3. Pick up a ticket from `tickets/in/` only when the owner asks for it.

## 3. Rules while you work

- `main` on GitHub is the only branch. Commit and push to `main` after verifying your
  changes. Ask the owner before publishing user-visible artifacts elsewhere (upstream PRs,
  releases).
- Run both gates before every push: `node --test tests/*.cjs` and `pytest tests -q` (see
  `docs/development.md` for the right Python interpreter). Then verify CI passes on the
  pushed commit. Report something as done or passing only when tool output proves it.
- This repo is public. Never commit hostnames, IP addresses, usernames, home paths, or
  secrets. Grep your diff before committing.
- Commit messages: do not add an attribution footer (owner decision D2).
- Live board tests: back up settings and every file you replace first, restore them
  afterwards, and prove the restore (`cmp`, plus a diff of settings against the backup).
  Any test that can push memory must have a SERVER-side guard (see `docs/HANDOFF.md`
  pitfalls).
- If a finding changes a decision, stop and report before changing direction.

## 4. Finish every session

1. Update `docs/HANDOFF.md` (state, open work, hazards, pitfalls) and
   `docs/DECISIONS.md` (new owner decisions, in the same session).
2. Tickets: `git mv` from `in/` to `out/` when you start a ticket; write its `Result`
   and `git mv` it to `done/` when finished, in the same commit as the work.
3. Commit, push, verify CI is green, and leave `git status` clean (put stray reports
   outside the repo).
4. Leave no background processes running and no board in a test state.
5. Report in a few lines: what works, what does not, and what the owner needs to do.
