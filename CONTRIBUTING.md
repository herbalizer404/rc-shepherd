# Contributing

- Keep the runtime free of third-party dependencies (standard library only, Python 3.11+).
- Every change comes with tests; coverage must stay at 100% of lines and branches.
- Tests must never start a real `claude` process: use the fake executable from `tests/conftest.py`.
- `install.sh` is POSIX sh (it runs under dash with `curl | sh`) and must pass `shellcheck --shell=sh`.
- Run before opening a pull request:

  ```bash
  .venv/bin/ruff check src tests
  PYTHONSAFEPATH=1 .venv/bin/coverage run -m pytest && .venv/bin/coverage report
  RC_SHEPHERD_INTEGRATION=1 .venv/bin/pytest tests/test_install_script.py
  # install.sh line coverage (must stay at 100%, checked in CI):
  mkdir -p coverage && INSTALL_SH_RUNNER="kcov --include-path=$PWD/install.sh $PWD/coverage/install-sh" \
    RC_SHEPHERD_INTEGRATION=1 .venv/bin/pytest tests/test_install_script.py
  ```

- Do not commit secrets, personal paths or logs containing session URLs.

## Releases

1. Set `__version__` in `src/rc_shepherd/__init__.py` and add its `## X.Y.Z` section to `CHANGELOG.md`.
2. Tag and push: `git tag -a vX.Y.Z -m "rc-shepherd X.Y.Z" && git push origin vX.Y.Z`.
3. `release.yml` runs the CI, checks that the tag matches the version, builds the wheel and sdist, and publishes a GitHub release with `SHA256SUMS`, `install.sh` and the changelog section.
4. PyPI (optional): once the PyPI project trusts `release.yml` (environment `pypi`), set the repository variable `PYPI_PUBLISH=true`; later tags are uploaded with trusted publishing, no token stored.
