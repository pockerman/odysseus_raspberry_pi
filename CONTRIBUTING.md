# Contributing

## Commit messages

This project follows the [Conventional Commits](https://www.conventionalcommits.org/en/v1.0.0/) specification.

```
<type>(<optional scope>): <description>

[optional body]

[optional footer(s)]
```

Allowed types:

| Type       | Use for                                               |
|------------|-------------------------------------------------------|
| `feat`     | A new feature                                         |
| `fix`      | A bug fix                                             |
| `docs`     | Documentation only                                    |
| `style`    | Formatting, spelling; no code behaviour change        |
| `refactor` | Code change that neither fixes a bug nor adds a feature |
| `perf`     | Performance improvement                               |
| `test`     | Adding or fixing tests                                |
| `build`    | Build system or dependencies (`uv`, `pyproject.toml`) |
| `ci`       | CI configuration (`.github/workflows`)                |
| `chore`    | Other maintenance (scripts, deploy, tooling)          |
| `revert`   | Reverts a previous commit                             |

Common scopes: `camera`, `motors`, `sensors`, `arduino`, `web`, `deploy`, `docs`.

Breaking changes are marked with `!` after the type/scope (e.g. `feat(arduino)!: change serial protocol`)
or a `BREAKING CHANGE:` footer.

Examples:

```
feat(camera): add a generated square path stream
fix(motors): stop both motors on serial timeout
chore(deploy): add deploy_web_server.py script
```

### Local check

Commit messages are validated by a `commit-msg` hook ([commitizen](https://commitizen-tools.github.io/commitizen/)).
Install it once after cloning:

```bash
uv tool install pre-commit   # or: pip install pre-commit
pre-commit install --hook-type commit-msg
```

You can also write commits interactively with `uvx --from commitizen cz commit`.

### Pull requests

PRs are squash-merged, so the **PR title** becomes the commit on `master`.
The `Conventional Commits` workflow rejects PR titles that do not follow the format.

### Releases

Versions and the changelog are derived from the commit history:

```bash
uvx --from commitizen cz bump   # bumps version in pyproject.toml, updates CHANGELOG.md, tags vX.Y.Z
```
