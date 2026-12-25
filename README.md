<p align="center">
  <img src="docs/images/banner.svg" alt="geiserx.github.io banner" width="900"/>
</p>

# geiserx.github.io

This user site only redirects to [cv.geiser.cloud](https://cv.geiser.cloud/), where the page and CV live (repository [GeiserX/cv](https://github.com/GeiserX/cv)).

It exists so that old links to geiserx.github.io keep working, and so that no custom domain sits on the user site: a custom domain here would be applied to every project site under geiserx.github.io/<repo>/ as well.

It also holds two things for the project sites:

- One small redirect page for each old docs address of a renamed repository. The list is `scripts/redirects.json`; after a change, run `python3 scripts/generate_stubs.py`. To drop a whole rename, delete its folder too. Other old addresses go through `404.html`.
- `robots.txt`, which keeps search engines away from the raw `index.md` copy of each docs page and lists every docs sitemap. Add a line when a new docs site goes live.

`python3 scripts/check_site.py` checks both; `--live` also asks the real addresses.

License: [GPL-3.0-or-later](LICENSE).
