# Continuous integration

GitHub Actions runs checks on hosted Ubuntu and Windows runners with Python 3.12.

Pull requests and pushes to `master` run lint and the routine simulated tests.
For a release rehearsal, select **Run workflow** in CI and enable the full test
suite. Both platforms run lint, all simulated tests with coverage and type
checks. Download the `distributions` artifact to inspect the wheel and source
archive. Manual runs never publish.

Each platform builds the source archive and wheel, runs the controller smoke test
with only the wheel and its runtime dependencies, then installs test dependencies.
The test suite runs from the unpacked source archive against the installed wheel.
The pytest source path override is disabled so a checkout cannot mask missing
files in the wheel.

## Publish a release

Set `__version__` in [version.py](../src/koheron/version.py) and merge the
change into `master`. To publish, push a tag matching the version of the
installed wheel. For example, from the commit for 1.0.0, run
`git tag v1.0.0` followed by `git push origin v1.0.0`.

Once both platforms pass the full checks, a separate job uploads the wheel
and source archive tested on Linux to [PyPI](https://pypi.org/project/koheron/).
Only that job can request a publishing token. For [Trusted Publishing](https://docs.pypi.org/trusted-publishers/adding-a-publisher/),
use the `ci.yml` workflow in `Koheron/koheron-py` and the GitHub environment
`pypi`.
