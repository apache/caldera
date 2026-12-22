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

Apache Caldera is a project of the Apache Software Foundation (ASF), in incubation. Everyone is welcome to contribute: code, documentation, tests, reviews of pull requests, bug reports, and answers to other users' questions.

# Getting in touch
* The project's discussions and decisions happen on the developer mailing list, dev@caldera.apache.org. Subscribe by sending an empty email to dev-subscribe@caldera.apache.org; the archive is at https://lists.apache.org/list.html?dev@caldera.apache.org.
* Issues and pull requests are on GitHub: https://github.com/apache/caldera.
* Report security issues privately, as [SECURITY.md](SECURITY.md) describes, never in a public issue.

# Reporting issues
* Describe (in detail) what should have happened. Include any supporting information (stack traces, errors, etc)
* Include any steps to replicate the issue
* Indicate OS and Python versions

# Development environment setup
1. Clone repository:
```
git clone https://github.com/apache/caldera.git --recursive
```

2. Create a virtualenv:
```
python3 -m venv venv
. venv/bin/activate
```

3. Install dependencies:
```
pip install -r requirements.txt -r requirements-dev.txt
```

4. Install the pre-commit hooks:
```
pre-commit install --install-hooks
```

# Developing
We use the basic feature branch GIT flow. Fork this repository and create a feature branch off of master and when ready, submit a pull request. Make branch names and commits descriptive. A pull request should solve one problem, not many.

* Tests should cover any code changes that you have made. The test that you write should fail without your patch.
* [Run tests](#run-the-tests)
* Running the server with `--insecure` (or `-E default`) rewrites `conf/default.yml` with hashed keys and passwords and drops its comments, including the license header, so do not commit that file after such a run.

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

# Code Coverage
You can generate code coverage reports manually or by running `tox`. To run them manually, you must have `coverage` installed and run the following commands:
```
coverage run -m pytest --asyncio-mode=auto tests
coverage report
coverage html
```
You can find the code coverage report in `htmlcov/index.html`

# Becoming a committer
Apache Caldera follows the ASF's meritocratic model. Committers are contributors who have earned write access through their contributions over time: code, documentation, reviews, and help on the mailing list and in issues all count. Any member of the Podling Project Management Committee (PPMC) can propose a contributor, and the PPMC discusses and votes on the proposal; the committers it elects are invited by email. To learn how contributing and committership work at the ASF, see https://community.apache.org/contributors/.
