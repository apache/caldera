<!--
  Licensed to the Apache Software Foundation (ASF) under one
  or more contributor license agreements.  See the NOTICE file
  distributed with this work for additional information
  regarding copyright ownership.  The ASF licenses this file
  to you under the Apache License, Version 2.0 (the
  "License"); you may not use this file except in compliance
  with the License.  You may obtain a copy of the License at

    http://www.apache.org/licenses/LICENSE-2.0

  Unless required by applicable law or agreed to in writing,
  software distributed under the License is distributed on an
  "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY
  KIND, either express or implied.  See the License for the
  specific language governing permissions and limitations
  under the License.
-->

# Releasing Apache Caldera (incubating)

This is the checklist for a release manager (RM). An ASF release is the
signed source archive. Docker images and other builds are convenience
binaries made from an approved release.

In the commands below, replace `<VERSION>` with the release version (for
example `5.4.0`) and `<RC>` with the release candidate (`rc1` for the first
candidate of a version, `rc2` for the next, and so on).

Policies this follows:

- Incubator release policy: <https://incubator.apache.org/policy/incubation.html#releases>
- Podling release guide: <https://incubator.apache.org/guides/releasemanagement.html>
- ASF release policy: <https://www.apache.org/legal/release-policy.html>
- Release distribution: <https://infra.apache.org/release-distribution.html>
- Third-party licenses: <https://www.apache.org/legal/resolved.html>

## One-time setup

- **Distribution directories.** Release candidates are staged in
  `https://dist.apache.org/repos/dist/dev/incubator/caldera/`, and approved
  releases go to `https://dist.apache.org/repos/dist/release/incubator/caldera/`
  (served from `https://downloads.apache.org/incubator/caldera/`). If either
  directory is missing, ask the mentors or open an INFRA ticket.
- **Signing key.** Use an RSA key of 4096 bits (at least 2048), created and
  kept on your own machine. Never create or store it on ASF hardware. Add its
  fingerprint to your profile at <https://id.apache.org> and publish it to a
  public keyserver.
- **KEYS.** Append your public key to the `KEYS` file in the release
  directory before you sign anything:

  ```sh
  svn checkout --depth files https://dist.apache.org/repos/dist/release/incubator/caldera caldera-release
  cd caldera-release
  (gpg --list-sigs <KEY_ID> && gpg --armor --export <KEY_ID>) >> KEYS
  svn add --force KEYS
  svn commit -m "Add <your name>'s key to KEYS" KEYS
  ```

  `svn add` is needed when KEYS is new; it has no effect when the file is already versioned.

  Never remove a key that signed a release that is still available.
- **Cryptography.** Caldera uses standard cryptography through third-party
  libraries and does not include their code (see the "Cryptographic Software
  Notice" in `README.md`). In December 2026 the project asked on the dev list
  about the export steps on <https://infra.apache.org/crypto.html>. The ASF
  Vice President, Legal Affairs
  [answered](https://lists.apache.org/thread/215o6cbk3yhwlr9yzr3j5j9h9n2rg8w3)
  that Caldera does not need a Section 742.15 notification, that release 5.4.0
  need not wait for an entry on the ASF exports page, and that the export
  policy is being updated. Before a later release is tagged or staged, check
  whether that page has changed, and follow the new version. Ask again if
  Caldera starts to use cryptography that is not standard or does not come
  from public libraries.

## 1. Prepare the release

- Set `__version__` in `app/version.py` to the release version.
- Check that `LICENSE`, `NOTICE` and `DISCLAIMER-WIP` (or `DISCLAIMER`) are
  current. `LICENSE` must list every bundled third-party file, with license
  texts under `licenses/`, and the release must not contain Category X
  material or compiled code.
- Check that the "Cryptographic Software Notice" in `README.md` still
  describes the cryptography the release uses, and settle the export steps
  (see "Cryptography" above) before step 2.
- Run the test suite.
- Write the release notes.

## 2. Tag and build the release candidate

```sh
git tag -s <VERSION>-<RC> -m "Apache Caldera (incubating) <VERSION> <RC>"
git push origin <VERSION>-<RC>
tools/release/make-source-release.sh <VERSION> <VERSION>-<RC>
```

The script writes these files to `dist/<VERSION>/`:

- `apache-caldera-<VERSION>-incubating-src.tar.gz`
- `apache-caldera-<VERSION>-incubating-src.tar.gz.asc`
- `apache-caldera-<VERSION>-incubating-src.tar.gz.sha512`

The archive holds the tracked files of the core repository at the tag, plus
one generated file, `plugin-revisions.txt`. Plugin submodules are not part of
the source release, so their directories are empty in the archive.
`plugin-revisions.txt` lists the path, pinned commit and repository URL of
each one, read from `.gitmodules` and the submodule entries of the tag, so
that the same plugins can be fetched for an unpacked archive. The
installation steps in `README.md` show how. Set `GPG_KEY` to choose the
signing key. `--no-sign` gives a dry run that cannot be released.

## 3. Stage the release candidate

```sh
svn checkout --depth empty https://dist.apache.org/repos/dist/dev/incubator/caldera caldera-dev
cd caldera-dev
mkdir <VERSION>-<RC>
cp /path/to/caldera/dist/<VERSION>/apache-caldera-<VERSION>-incubating-src.tar.gz{,.asc,.sha512} <VERSION>-<RC>/
svn add <VERSION>-<RC>
svn commit -m "Stage Apache Caldera (incubating) <VERSION> <RC>"
```

The Apache Trusted Releases platform (<https://releases.apache.org>, in beta)
can stage and publish the files instead.

## 4. Vote

A podling release needs two votes, which can run one after the other or at
the same time. Each vote stays open for at least 72 hours.

1. **PPMC vote** on dev@caldera.apache.org. It passes with at least three +1
   votes from PPMC members and more +1 than -1 votes from PPMC members.
2. **IPMC vote** on general@incubator.apache.org. It passes with at least
   three binding +1 votes from Incubator PMC members and more binding +1 than
   binding -1 votes.

Each `[VOTE]` email gives the tag and its commit id, the staging URL, the
KEYS URL, the SHA-512 checksum, the release notes, and the voting period.
Reviewers check:

```sh
gpg --import KEYS
gpg --verify apache-caldera-<VERSION>-incubating-src.tar.gz.asc apache-caldera-<VERSION>-incubating-src.tar.gz
sha512sum --check apache-caldera-<VERSION>-incubating-src.tar.gz.sha512
```

On macOS, use `shasum -a 512 --check` in place of `sha512sum --check`.

They also check that the file name includes "incubating", that LICENSE,
NOTICE and the disclaimer are present and correct, and that the archive
matches the tag. The only file in the archive that is not in the tag is
`plugin-revisions.txt`; its paths and commits match the output of
`git ls-tree <VERSION>-<RC> plugins/`, and its URLs match `.gitmodules`.

Then they install and test the unpacked archive itself, because the archive
is what is released. The server, and the tests that use plugin files, need
the plugins: fetch them into the unpacked archive as `README.md` describes.
`tox -e py312` runs the tests on Python 3.12; `tox.ini` names the other
versions. A clone of the tag is useful to compare with, but testing it does
not replace this.

Close each vote with a `[RESULT][VOTE]` email that lists the votes. If the
candidate fails, fix the problems, tag the next candidate (`rc2` after `rc1`,
and so on) and start again from step 2. A candidate that will not be
released is closed with a `[CANCELLED][VOTE]` email on each list where its
vote is open, and its folder is removed from the dev directory:

```sh
svn rm https://dist.apache.org/repos/dist/dev/incubator/caldera/<VERSION>-<RC> \
       -m "Remove Apache Caldera (incubating) <VERSION> <RC>"
```

## 5. Publish

After both votes pass:

```sh
svn mv https://dist.apache.org/repos/dist/dev/incubator/caldera/<VERSION>-<RC> \
       https://dist.apache.org/repos/dist/release/incubator/caldera/<VERSION> \
       -m "Release Apache Caldera (incubating) <VERSION>"
git tag -s <VERSION> <VERSION>-<RC>^{} -m "Apache Caldera (incubating) <VERSION>"
git push origin <VERSION>
```

`<RC>` here is the candidate that passed both votes. The release tag goes on
the same commit as that candidate's tag.

- Wait at least an hour for the CDN, then update the download page. Link the
  archive through `https://www.apache.org/dyn/closer.lua/incubator/caldera/<VERSION>/...`,
  and link the `.asc`, `.sha512` and `KEYS` files on
  `https://downloads.apache.org/incubator/caldera/`.
- If you create a GitHub release for the tag, link it to the download page
  and attach no files: the project publishes release files only on the ASF
  distribution servers. Include the text of the incubation disclaimer in the
  description of the GitHub release.
- Do not run the "Create and publish a Docker image" workflow. Publishing
  container images is on hold until the dev list agrees where they are
  published and what they contain. Docker images are not part of the ASF
  release: the release is the signed source archive.
- Announce the release from your @apache.org address to announce@apache.org
  (moderated, so it can take hours to appear), with copies to
  dev@caldera.apache.org and general@incubator.apache.org. Link the download
  page rather than the files, say in one sentence what Apache Caldera is (the
  first sentence of the README does), and include the incubation disclaimer.
- Remove releases that are no longer current from the release directory.
  They stay available on <https://archive.apache.org/dist/incubator/caldera/>.
