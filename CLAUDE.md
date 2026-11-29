# Working agreement — sysible-server

## 🚫 NEVER build an ISO unless explicitly told to — HARD RULE
Do **NOT** trigger a Sysible Linux ISO build under any circumstances unless the user, in
that same message, explicitly tells you to build / kick / cut / rebuild an ISO (e.g. running
the `iso.yml` workflow / `actions_run_trigger` / `workflow_dispatch`).

Committing and pushing changes is fine. **Building the ISO is not** — wait to be told. Do not
infer permission from "test it", "make a release", or the fact that you built one earlier.
If you think an ISO is needed, **ask first and stop**. When in doubt, do not build.

## 🧊 An ISO build FREEZES the work — HARD RULE
The moment an ISO build is triggered, it builds **the commit that was on `main` at that
second**. Anything committed afterwards is not in it. So:

**Before triggering:** finish and push everything that belongs in the ISO. The build is the
*last* thing, not something to start while work is still in flight.

**After triggering, do not commit anything that goes into an ISO** — no app code, no
`live-build/` files, no hooks, no installer, no compose. Wait for the build to finish.

Why this is a rule and not a preference: a build takes 30–45 minutes, so work done during
it *looks* finished and is not in the artifact the user is waiting for. Exactly that
happened — a Server ISO was cut, then an updater credential fix and a SLEP feature were
committed, and the finished ISO contained neither. The user had to notice from the Actions
list. That is the user doing my job.

If something genuinely must change mid-build (a broken build, a security fix), **say so and
stop**. Tell the user the build is now stale, what is missing, and let them decide whether
to cancel, let it finish, or rebuild. Do not quietly keep committing and do not rebuild on
your own — the rule above still applies.

Tests and docs that cannot reach the ISO are the one exception, and only if you have checked
that they cannot. When unsure, treat it as code and wait.

## ✅ "Done" means VERIFIED, not just committed — HARD RULE
Before triggering a build, re-check whatever was changed **last**, and above all anything
**ported between the two editions**. A clean `git status` is not evidence that the work is
right — it only says nothing is unsaved.

This is not hypothetical. A Workstation ISO was cut and failed 21 minutes in because the
Kubernetes port had been done by **copying Sysible Server's hooks over the Workstation's**.
That destroyed 448 lines of checks unique to that edition (the GNOME theme and greeter
branding, the shell extensions, the Calamares polkit rule, the live-installer sudo
fallback, the avatar unit, the arm64 bootloader split), and it deleted the VSCodium install
while leaving `codium` in the verify loop — an image demanding a program nothing installs.
The whole test suite passed on that tree, because nothing compared a hook to the edition it
belongs to. The build was triggered anyway, because everything was committed and pushed.

**The editions are NOT interchangeable, and neither are their commit messages.** Never port
a change between them by copying a file over the other. Apply the change to each file in
place, then diff the two and account for every difference that remains. Write each
repository its own commit message describing what happened *in that repository* — reusing
one across both put a message about restoring the Workstation's hook into Server's history,
where nothing of the sort had happened.
