# Working in this repository

## Branches
- `main` is the released branch. Do not push to it directly.
- `dev` is the working branch. Commit and push changes to `dev`
  (`git push -u origin dev`).
- To release work, open a pull request from `dev` into `main`, and leave the merge
  to the repository owner unless they ask you to merge it.
- `docker` is `main` plus the `container/` build files, and `docker-dev` is `dev` plus
  the same files. GitHub Actions keep them in step (`.github/workflows/`): a push to
  `main` or `dev` is merged into `docker` or `docker-dev`, and a change to
  `container/` on `docker` is copied to `docker-dev`. Change the container files on
  `docker`, not on the other branches.

## Project layout
- `hmcse/se_server.py`: Support Element. Runs on the Hercules server and owns one CPC;
  each image is its own Hercules process.
- `hmcse/hmc_server.py`: Hardware Management Console. Manages several SEs through each
  SE's API token.
- `hmcse/selink.py`: the HMC's connection to a Support Element: `SELink` (what all have
  in common) and `HercSELink` (HERC-SE's own SE).
- `hmcse/ferrite.py`: `FerriteSELink`, which translates the HMC's requests and the events
  to and from the API of a Ferrite SE (`/api/v1`). A path it does not translate is refused.
- `hmcse/ferrite_files.py`: the part of it that works on the CPC's files (media, mounts,
  profiles, profile data, backups).
- `hmcse/hercules.py`: controls one Hercules process (EXTERNALGUI mode: commands on
  stdin, log on stdout, status on stderr).
- `hmcse/common.py`: users, logon sessions, roles, event hub, shared by both servers.
- `hmcse/console.py`: telnet relay from the SE to an image's Hercules console port,
  used by the HMC-only Integrated 3270 / ASCII Console tasks.
- `web/`: the browser interface, shared by SE and HMC (`app.js`, `wm.js` window
  manager, `icons.js`, `os2.css`).
- `tests/`: the pytest suite (`tests/README.md`): fast, browser and hercules tiers;
  `.github/workflows/tests.yml` runs it. Add or update a test with each change, and
  run `python3 -m pytest` before pushing.

## Conventions
- Icons are original drawings. Do not add IBM artwork; users can put their own images
  in `web/icons/custom/` (git-ignored).
- The HMC shows no watermark background; only the SE does.
- The integrated consoles are HMC tasks only; the SE serves them only to an HMC
  (API token), never in its own interface.
