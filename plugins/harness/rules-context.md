# Bash facts

- `rg 'a\|b'` matches a literal pipe and silently returns nothing. Use `rg 'a|b'`. (Blocked by hook.)
- A gate command's exit code must survive: `make ci | tail` reports tail's status. Use `set -o pipefail`, or run it unpiped.
- Shell variables do not persist between Bash calls. Keep dependent steps in one call or one script.
- Never print secret values. Check presence with `test -n "$VAR"`.
- Multi-line commit messages: write a file and use `git commit -F <file>`.
