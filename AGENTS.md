# AGENTS.md

This repository is public. It holds how Podverse bots behave: prompts, personalities,
and publish scripts.

Do not commit runtime state or anything learned from a run. That includes alert
cursors, fingerprints, private findings, handoffs, session files, tokens, keys,
passwords, logs, customer text, and a person's email, name, or account id. Those
files stay on the operator's computer.

Do not name an operator's machines, home network, or chat room ids. The operator
brings the computer. Hermes, Matrix, Element, and GitHub are the stack.

A product fact stays in `podverse/podverse`. A change to what a bot may do is a
change in this repository. `scripts/check-public.sh` refuses state files and
secret-shaped text before a push is trusted. The GitHub Action runs that check.
