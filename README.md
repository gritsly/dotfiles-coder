# Coder Defaults

This repository keeps Coder's default home-directory files in place and applies only small user-specific additions.

`setup` installs:

- `${CLAUDE_CONFIG_DIR:-~/.claude}/CLAUDE.md`
- `${CODEX_HOME:-~/.codex}/AGENTS.override.md`, holding the personal rules followed by the team rules from `~/AGENTS.md`
- `~/.gemini/GEMINI.md`, with the same content, for Antigravity
- the Antigravity CLI `~/.local/bin/agy`, from the official installer, when it is absent. To use it, run `agy` and sign in to a paid plan. Do not use it on a free plan.
- the global git `user.name`, and `user.email` from `DOTFILES_GIT_EMAIL` or else from the Claude Code login
- the `switchboard` skill in `${CLAUDE_CONFIG_DIR:-~/.claude}/skills/switchboard`, and removes the earlier `hal` skill
- `~/.zshrc.user`, sourced from the existing `~/.zshrc` after Oh My Zsh loads
- `~/.ssh/ssh_config.user`, included by the devcontainer's existing SSH setup
- `C.UTF-8` as the interactive shell locale
- zsh as the login shell
- `fd`, installed through `fd-find` when needed
- personal aliases, functions, and fzf settings for the devcontainer-provided tools

Coder runs `setup` outside a login shell. `setup` therefore sources `/etc/profile.d/config-dirs.sh` when it exists, so `CLAUDE_CONFIG_DIR` and `CODEX_HOME` match the devcontainer.

It does not replace the default `.zshrc`, `.vimrc`, `.tmux.conf`, `.bashrc`, or `.gitconfig`. It sets only the git identity keys in `.gitconfig`.

The `switchboard` skill coordinates Orca workers: Claude coordinates, work goes to the Claude, Codex, or Antigravity subscription with the most weekly spare capacity, and another model family reviews it. See `dotfiles.codespaces/skills/switchboard/README.md`. Tests: `python3 -m unittest tests/test_switchboard.py`.

The portable agent instruction source is `dotfiles.codespaces/AGENTS.md`. The installer copies it to Claude's `CLAUDE.md` path. Claude then loads the team rules from a parent folder's `CLAUDE.md` and the repo rules after it. Codex reads only one global file, and `AGENTS.override.md` replaces the team `AGENTS.md` that the devcontainer links there. The installer therefore writes the personal rules followed by the team rules from `~/AGENTS.md` into the override, once per run. Codex then loads personal, team and repo rules in that order. Without `~/AGENTS.md`, the override holds the personal rules only.
