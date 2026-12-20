/*
 * Licensed to the Apache Software Foundation (ASF) under one
 * or more contributor license agreements.  See the NOTICE file
 * distributed with this work for additional information
 * regarding copyright ownership.  The ASF licenses this file
 * to you under the Apache License, Version 2.0 (the
 * "License"); you may not use this file except in compliance
 * with the License.  You may obtain a copy of the License at
 *
 *   http://www.apache.org/licenses/LICENSE-2.0
 *
 * Unless required by applicable law or agreed to in writing,
 * software distributed under the License is distributed on an
 * "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY
 * KIND, either express or implied.  See the License for the
 * specific language governing permissions and limitations
 * under the License.
 */

module.exports = {
    plugins: [
        "html",
        "jinja2"
    ],
    extends: "airbnb-base",
    env: {
        browser: true,
        es2021: true,
        jquery: true
    },
    parserOptions: {
        ecmaVersion: 12
    },
    globals: {
        stream: "readonly",
        restRequest: "readonly",
        certificates: "readonly"
    },
    rules: {
        "camelcase": "off",
        "comma-dangle": "off",
        "eqeqeq": "off",
        "func-names": "off",
        "guard-for-in": "off",
        "indent": ["error", 4],
        "max-len": "off",
        "newline-per-chained-call": "off",
        "no-alert": "off",
        "no-await-in-loop": "off",
        "no-case-declarations": "off",
        "no-console": "off",
        "no-labels": "off",
        "no-param-reassign": "off",
        "no-plusplus": "off",
        "no-restricted-globals": "off",
        "no-restricted-syntax": "off",
        "no-tabs": "off",
        "no-undef": "off",
        "no-unused-vars": "off",
        "no-use-before-define": "off",
        "no-useless-escape": "off",
        "no-var": "off",
        "object-shorthand": "off",
        "prefer-const": "off",
        "prefer-destructuring": "off"
    }
};