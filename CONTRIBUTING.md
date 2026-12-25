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

# Contributing to Apache Caldera (incubating)

Apache Caldera is a project of the Apache Software Foundation (ASF), in incubation. Everyone is welcome to contribute, and we would love to have you involved.

# Ways to contribute
Pick whatever interests you. Much of it needs no code:
* **Code and tests:** fix a bug, add a feature or write a missing test, in the core or in a plugin.
* **Documentation:** correct a step that did not work for you, or explain something that was hard to follow.
* **Trying things out:** test an open pull request on your system and say what you saw, or reproduce a reported issue.
* **Helping others:** answer a question, or welcome someone who has just arrived.
* **Security knowledge:** suggest an ability, an adversary profile or a detection, or check how abilities are mapped to ATT&CK.

Your first step can be small: say hello, test one pull request, or correct one sentence. There are no minimum hours, and questions are welcome at any point.

# Getting in touch
* The project's discussions and decisions happen on the developer mailing list, dev@caldera.apache.org. Subscribe by sending an empty email to dev-subscribe@caldera.apache.org; the archive is at https://lists.apache.org/list.html?dev@caldera.apache.org.
* For questions and to get to know people, join us on Discord: https://discord.gg/mJsTuhZ88T. Decisions stay on the mailing list, so if a chat leads to a proposal, bring it there.
* Issues and pull requests are on GitHub: https://github.com/apache/caldera.
* Report security issues privately, as [SECURITY.md](SECURITY.md) describes, never in a public issue.

# Reporting issues
* Describe (in detail) what should have happened. Include any supporting information (stack traces, errors, etc)
* Include any steps to replicate the issue
* Indicate OS and Python versions

# Finding a first task
* Join the developer mailing list, as [Getting in touch](#getting-in-touch) describes. A confirmation email comes back; reply to it to finish joining. Then say hello and tell us what you would like to work on.
* Look through the issues labelled [good first issue](https://github.com/apache/caldera/labels/good%20first%20issue) and [help wanted](https://github.com/apache/caldera/labels/help%20wanted). If nothing there suits you, reproduce an issue labelled [Needs investigation](https://github.com/apache/caldera/labels/Needs%20investigation) and report what you saw, add a missing test, correct documentation that is unclear or out of date, or try out an open [pull request](https://github.com/apache/caldera/pulls) and comment on it.
* Comment on the issue before you start, so that two people do not do the same work. Discuss a large change on the mailing list first.
* Each plugin has its own repository, linked from the [README](README.md#plugins). Send a change to a plugin there. The user documentation is the [Fieldmanual](https://github.com/mitre/fieldmanual) plugin.
* Ask questions on Discord, on the mailing list, on the issue or pull request itself, or in [GitHub Discussions](https://github.com/apache/caldera/discussions/categories/q-a).

# Development environment setup
These steps are for Linux and macOS.

1. Clone repository:
```
git clone https://github.com/apache/caldera.git --recursive
```

2. Go into the new directory and create a virtualenv. Caldera needs Python 3.11 or later; the project's checks run on 3.11, 3.12, 3.13 and 3.14. `python3 --version` shows yours:
```
cd caldera
python3 -m venv venv
. venv/bin/activate
```

3. Install dependencies:
```
pip install -r requirements.txt -r requirements-dev.txt
pip install -r plugins/debrief/requirements.txt -r plugins/fieldmanual/requirements.txt -r plugins/training/requirements.txt
```

The second line is for the debrief, fieldmanual and training plugins, which are enabled by default. Without it, the tests of all plugins (`tests/all_plugins`) leave them out.

4. Install the pre-commit hooks:
```
pre-commit install --install-hooks
```

5. Create an empty folder that one of the tests, `test_home`, looks for. It normally holds the built web interface. While it is empty, pytest reports that test as an expected failure (`xfailed`), which is fine:
```
mkdir -p plugins/magma/dist/assets
```

6. Check the setup by running one small test file:
```
python -m pytest --asyncio-mode=auto tests/utility/test_ip_rule.py
```
While you work, run the test file for the code you are changing in the same way. Before you open a pull request, [run all the tests](#run-the-tests).

To start the server, follow [Installation](README.md#installation) in the README. Running the server can change `conf/default.yml`, `conf/agents.yml` and `conf/payloads.yml`; leave these files out of your commits, unless your change is about them.

To work on the web interface, use [User Interface Development](README.md#user-interface-development) in the README, and start the server from the top folder of the clone.

# Developing
We use the basic feature branch GIT flow. Fork this repository and create a feature branch off of master and when ready, submit a pull request. Make branch names and commits descriptive. A pull request should solve one problem, not many.

* Tests should cover any code changes that you have made. The test that you write should fail without your patch.
* [Run tests](#run-the-tests)
* Running the server with `--insecure` (or `-E default`) rewrites `conf/default.yml` with hashed keys and passwords and drops its comments, including the license header, so do not commit that file after such a run.

# Opening a pull request
If you have not used Git on this computer before, first set the name and email address that your commits will show:
```
git config --global user.name "Your Name"
git config --global user.email "you@example.org"
```

1. Create a branch, make your change and commit it. Add only the files that you meant to change; `git status` also lists files that the server or the tests left behind. The pre-commit hooks check the style and security of the files you commit; if they stop the commit, fix what they report, then add and commit the files again:
```
git checkout -b my-change
git add path/to/changed_file.py
git commit -m "Describe the change"
```

2. Fork the repository on GitHub, then push the branch to your fork:
```
git remote add fork https://github.com/<your-username>/caldera.git
git push fork my-change
```

3. Open a pull request against the `master` branch of apache/caldera. In the description, say what changed, why, and how you tested it, and link the issue.

What happens next:
* Automated checks run the tests, a style check and security checks. Unless you are a committer, a committer may have to start them, also after you push more commits. Until then they wait for approval; that does not mean that something is wrong with your pull request.
* A committer reviews the change and may ask questions or request changes. To update the pull request, push more commits to the same branch.
* Once the checks pass and a committer has approved it, the pull request can be merged. It becomes a single commit on `master`.
* If you are waiting for an answer, comment on the pull request or write to the mailing list.

# License and AI tools
* You contribute under the [Apache License 2.0](LICENSE). A small pull request needs no paperwork; a large contribution, or becoming a committer, needs a signed [Individual Contributor License Agreement (ICLA)](https://www.apache.org/licenses/contributor-agreements.html).
* If you used a generative AI tool, follow the [ASF guidance](https://www.apache.org/legal/generative-tooling.html): make sure that you have the right to contribute its output and, as the guidance recommends, name the tool in the commit message, for example `Generated-by: <Name of Tool> <Version>`.

# Run the tests
Tests can be run by executing:
```
python -m pytest --asyncio-mode=auto tests
```
This will run all unit tests of the core framework in your current development environment. Depending on the level of the change, you might need to run the test suite on various versions of Python. The unit testing pipeline will run the entire suite across multiple Python versions that we support when you submit your PR.

We utilize `tox` to test Caldera in multiple versions of Python. This will only run if the interpreter is present on your system. To run tox, execute:
```
tox
```

tox also installs the packages of the debrief, fieldmanual and training plugins, so check out the plugin folders first (`git submodule update --init`); without them it stops before the first test.

# Code Coverage
You can generate code coverage reports manually or by running `tox`. To run them manually, you must have `coverage` installed and run the following commands:
```
coverage run -m pytest --asyncio-mode=auto tests
coverage report
coverage html
```
You can find the code coverage report in `_htmlcov/index.html`.

# Becoming a committer
Apache Caldera follows the ASF's meritocratic model. Committers are contributors who have earned write access through their contributions over time: code, documentation, reviews, and help on the mailing list and in issues all count. Any member of the Podling Project Management Committee (PPMC) can propose a contributor, and the PPMC discusses and votes on the proposal; the committers it elects are invited by email. To learn how contributing and committership work at the ASF, see https://community.apache.org/contributors/.
