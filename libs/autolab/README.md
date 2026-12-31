# autolab

Shared research infrastructure for AutoLab's labs. Code moves here once labs show a recurring need for it.

## Use a release in a lab

Labs pin a release tag, so they keep working as `autolab` changes. From the lab's
directory, run this to add `autolab` or switch to another release:

```shell
uv add "autolab @ git+https://github.com/jacksampiere/autolab#subdirectory=libs/autolab" --tag autolab-v0.1.0
```

Then run the lab's tests and commit its `pyproject.toml` and `uv.lock`.

## Test local changes in a lab

To use your working copy of `autolab`, including uncommitted changes, for one command,
run this from the lab's directory:

```shell
uv run --with-editable ../../libs/autolab pytest
```

Replace `pytest` with any command. The lab's pin and lockfile do not change.

For a longer session, or for an editor or notebook that uses the lab's `.venv`, install
the working copy there:

```shell
uv pip install -e ../../libs/autolab
uv run --no-sync pytest
```

Keep using `--no-sync`, because a plain `uv run` can restore the pinned release. Run
`uv sync` when you are done to return to the lab's locked dependencies.

## Release a new version

1. From `libs/autolab/`, run the tests and set the new version. Skip the version
   command for the first release, which is already set to `0.1.0`.

   ```shell
   uv run pytest
   uv version 0.2.0
   ```

2. In `CHANGELOG.md`, move the "Unreleased" entries under a heading for the new version.
3. Commit the changes, get them onto `main`, and wait for CI to pass.
4. From an up-to-date `main`, tag the release and push the tag:

   ```shell
   git switch main
   git pull --ff-only
   git tag -a autolab-v0.2.0 -m "autolab 0.2.0"
   git push origin autolab-v0.2.0
   ```

Never move or reuse a tag. If a release has a problem, publish a new version.
Existing labs stay on their current release until you upgrade them.
