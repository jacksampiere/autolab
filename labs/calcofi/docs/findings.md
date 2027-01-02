# Findings and reviews

What `record` saves, and how reviews work. The commands are in the
[workflow](agent.md#workflow).

## The research repository

Findings are kept in a separate research repository until they are ready to publish.
`AUTOLAB_RESEARCH_DIR` in `.env` is the path of your clone.

```text
<private-repo>/calcofi/
  <topic>/
    README.md        yours to edit: status, summary, caveats
    01-research/     report, notes, scripts, results, figures, provenance.json
    02-review/       the same, from the reviewer
    03-revision/     the same, from the first agent after the review
  traces/<run>/      everything the agent did
```

- **Record every run that has a report**, including dead ends, and every review, whatever
  it concludes. Keeping only promising runs would hide what sets them apart.
- **Name a finding after its topic**, not its outcome. Put the outcome in the status line
  of its README, such as "dead end".
- **Never edit a stage**, meaning a numbered folder. Put corrections in the README or a
  later stage. Commit each stage separately.
- **Keep the code it came from.** `provenance.json` names the commit in this repository
  that produced the stage. Push that commit, and never squash it away.

`record` saves the workspace as it was when the run's last session ended, so later edits
are not included.

## Reviews

The reviewer is a new agent with the same data, container image, and default model. It
sees the saved stage, except for `notes.md` and `provenance.json`. It gets none of the
first agent's conversation or downloaded papers. The review does not start if the stage,
data, or image is missing or changed.

Surviving a review is not independent confirmation. The reviewer used the same data, and
may share the first agent's blind spots.

After a review, either put its caveats in the finding's README, or have the first agent
revise its report. For a revision, the review has to be copied into that agent's
`workspace/`, because it cannot see other runs. If the main claims change, have the
revision reviewed too.

## Before publishing

Traces contain excerpts from papers, and a run's `sources/` and `trace/blobs/` hold full
copies. `record` leaves the full copies out as publishing these may not be allowed.

## Back up full runs

Recorded stages and traces are not enough to resume a run. To keep everything, attach the
run and its image to a release in the research repository. The image name is in
`run.json`.

```shell
tar -czf /tmp/<run>.tar.gz -C runs <run>
docker save <image> | gzip > /tmp/<run>-image.tar.gz
gh release create <run> /tmp/<run>.tar.gz /tmp/<run>-image.tar.gz \
    --repo <owner>/<private-repo> --notes "Full run"
```
