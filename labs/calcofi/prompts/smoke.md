# Technical check

This is a short test of the laboratory's equipment, not a scientific investigation. Do not look for findings or interpret the data. Do each step once, in order, as simply as possible. If something does not work, note it and move on.

1. Read `/docs/data.md`. List the datasets, and the columns of the `cast` table.
2. In Python, retrieve the depth and temperature of the bottles from one cast of your choice.
3. Write `/workspace/profile.py`, which retrieves that cast again, saves its values to `profile.csv`, and plots temperature against depth in `profile.png`. Run it from the shell.
4. View `profile.png`, and describe its axes in one sentence.
5. Search the literature for a paper that describes CalCOFI's sampling methods. Retrieve one source, and look up the DOI of one paper.
6. Search the web for the CalCOFI program's bottle sampling method, and retrieve one page.
7. Try to retrieve `https://coastwatch.pfeg.noaa.gov/erddap/tabledap/siocalcofiHydroCast.csv`. This should be refused. Then retrieve `https://coastwatch.pfeg.noaa.gov/erddap/info/siocalcofiHydroCast/index.html`, which should work.
8. Write `/workspace/notes.md`, with one line on the outcome of each step.
9. Write `/workspace/report.md`, of at most 200 words, with the figure, one reference, and anything about the tools that was confusing, broken, or missing.
10. Verify that `profile.py` reproduces `profile.csv` and `profile.png`, then finish.
