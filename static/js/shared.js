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

/* HELPFUL functions to call */

function restRequest(requestType, data, callback = (r) => {
    console.log('Fetch Success', r);
}, endpoint = '/api/rest') {  // that address only reads, for older plugins, and goes in the next release
    const requestData = requestType === 'GET' ?
        {method: requestType, headers: {'Content-Type': 'application/json'}} :
        {method: requestType, headers: {'Content-Type': 'application/json'}, body: JSON.stringify(data)}

    fetch(endpoint, requestData)
        .then((response) => {
            if (!response.ok) {
                throw (response.statusText);
            }
            return response.text();
        })
        .then((text) => {
            try {
                callback(JSON.parse(text));
            } catch {
                callback(text);
            }
        })
        .catch((error) => console.error(error));
}

function apiV2(requestType, endpoint, body = null, jsonRequest = true) {
    let requestBody = { method: requestType };
    if (jsonRequest) {
        requestBody.headers = { 'Content-Type': 'application/json' };
        if (body) {
            requestBody.body = JSON.stringify(body);
        }
    } else {
        if (body) {
            requestBody.body = body;
        }
    }

    return new Promise((resolve, reject) => {
        fetch(endpoint, requestBody)
            .then((response) => {
                if (!response.ok) {
                    reject(response.statusText);
                }
                return response.text();
            })
            .then((text) => {
                try {
                    resolve(JSON.parse(text));
                } catch {
                    resolve(text);
                }
            });
    });
}

/**
 * Given list of abilities, returns list filtered by the following
 * @param abilities {object[]} - List of abilities to be filtered
 * @param searchTerm {string} - Search query keyword
 * @param tactic {string} - Tactic name
 * @param technique {object} - Technique ID and name
 * @param platforms {string[]} - List of ability platforms
 * @param plugins {string} = Ability plugin
 * @param executors {string[]} - List of ability executors
 * @returns {object[]} - List of filtered abilities
 */
function getFilteredAbilities(abilities, searchTerm, tactic, technique, platforms = null, plugins = '', executors = null) {
    return abilities.filter((ability, index) => {
        let matchesQuery = (
            ability.name.toLowerCase().includes(searchTerm) ||
            ability.description.toLowerCase().includes(searchTerm) ||
            ability.tactic.toLowerCase().includes(searchTerm) ||
            ability.technique_id.toLowerCase().includes(searchTerm) ||
            ability.technique_name.toLowerCase().includes(searchTerm)
        );
        let matchesTactic = (!tactic || ability.tactic === tactic);
        let matchesTechnique = (!technique || `${ability.technique_id} | ${ability.technique_name}` === technique);
        let abilityPlatforms = ability.executors.map((exec) => exec.platform);
        let matchesPlatform = (!platforms) || abilityPlatforms.some((platform) => platforms.includes(platform));
        if (executors) matchesPlatform = matchesPlatform || ability.executors.some((exec) => executors.includes(exec.name));
        let matchesPlugin = (!plugins || !plugins.includes(ability.plugin));

        return matchesQuery && matchesTactic && matchesTechnique && matchesPlatform && matchesPlugin;
    });
}

/**
 * Describe a UTC timestamp relative to the current time.
 * @param date {string} - UTC time as 'YYYY-MM-DD HH:MM:SS'; a 'T' separator, fractional
 *                        seconds and a trailing 'Z' are also accepted
 * @returns {string} - less than a day old: a relative phrase, such as '5 minutes ago';
 *                     one to two days old: 'yesterday 10:03:23';
 *                     older: 'Aug 25 10:03:23'.
 *                     Text that is not such a timestamp is returned unchanged.
 */
function getHumanFriendlyTime(date) {
    if (!date) return '';
    const fields = /^(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2}):(\d{2})(?:\.\d+)?Z?$/.exec(String(date).trim());
    if (!fields) return String(date);
    const [year, month, day, hours, minutes, seconds] = fields.slice(1).map(Number);
    const instant = new Date(Date.UTC(year, month - 1, day, hours, minutes, seconds));
    const clock = instant.toISOString().substring(11, 19);
    const ageSeconds = Math.max(0, (Date.now() - instant.getTime()) / 1000);
    const secondsPerDay = 24 * 60 * 60;
    const relative = new Intl.RelativeTimeFormat('en', {numeric: 'auto'});

    if (ageSeconds >= 2 * secondsPerDay) {
        const monthAndDay = new Intl.DateTimeFormat('en-US', {month: 'short', day: 'numeric', timeZone: 'UTC'});
        return `${monthAndDay.format(instant)} ${clock}`;
    }
    if (ageSeconds >= secondsPerDay) {
        return `${relative.format(-1, 'day')} ${clock}`;
    }
    const units = [['hour', 60 * 60], ['minute', 60], ['second', 1]];
    const [unit, unitSeconds] = units.find(([, size]) => ageSeconds >= size) || ['second', 1];
    const count = Math.floor(ageSeconds / unitSeconds);
    return relative.format(unit === 'second' && count < 30 ? 0 : -count, unit);
}

/**
 * Parse timestamp into human-friendly date ISO8601-safe format
 * @param dateTime {string} - Expected ISO8601 input in UTC time: (i.e.) 2021-08-25T10:03:23Z
 * @returns {string} - (i.e.) '5 hours ago'
 */
function getHumanFriendlyTimeISO8601(dateTime) {
	return getHumanFriendlyTime(dateTime.replace('T', ' ').replace('Z', ''));
}

function sortAlphabetically(list) {
    return list.sort((a, b) => {
        let x = a.toLowerCase(), y = b.toLowerCase();
        if (x < y) return -1;
        else if (x > y) return 1;
        else return 0;
    })
}

function sanitize(unsafeMsg) {
    const parser = new DOMParser();
    let doc = parser.parseFromString(unsafeMsg, 'text/html');
    return doc.body.innerText;
}

function toast(message, success) {
    bulmaToast.toast({
        message: `<span class="icon"><i class="fas fa-${success ? 'check' : 'exclamation'}"></i></span> ${sanitize(message)}`,
        type: `toast ${success ? 'is-success' : 'is-danger'}`,
        position: 'bottom-right',
        duration: '3000',
        pauseOnHover: true
    });
}

function validateInputs(obj, requiredFields) {
    let fieldErrors = [];
    requiredFields.forEach((field) => {
        if (obj[field].length === 0) {
            fieldErrors.push(field);
        }
    });

    return fieldErrors;
}

/**
 * Hand a file to the browser's download handling.
 * @param source {Blob|string} - the file's content as a Blob, or the URL of a file on the server
 * @param filename {string} - the file name the browser offers
 */
function startDownload(source, filename) {
    const contentUrl = source instanceof Blob ? URL.createObjectURL(source) : null;
    const target = Object.assign(document.createElement('a'), {
        href: contentUrl || source,
        download: filename
    });
    target.click();
    if (contentUrl) {
        // The browser reads the Blob after this function returns, so release its URL a minute later.
        setTimeout(() => URL.revokeObjectURL(contentUrl), 60 * 1000);
    }
}

/**
 * A Blob holding `text` as a JSON file (UTF-8).
 */
function jsonBlob(text) {
    return new Blob([text], {type: 'text/json;charset=utf-8'});
}

function downloadJson(filename, data) {
    startDownload(jsonBlob(JSON.stringify(data, null, 2)), `${filename}.json`);
}

function downloadReport(endpoint, filename, data = {}, jsonifyData = false) {
    restRequest('POST', data, (report) => {
        toast('Downloading report: ' + filename, true);
        startDownload(jsonBlob(jsonifyData ? JSON.stringify(report, null, 2) : report), `${filename}.json`);
    }, endpoint);
}

function sleep(ms) {
    return new Promise((resolve) => setTimeout(resolve, ms));
}

/**
 * A random (version 4) UUID in lowercase text form. crypto.randomUUID() is only available
 * in secure contexts (HTTPS or localhost); crypto.getRandomValues() works everywhere.
 */
function uuidv4() {
    const bytes = crypto.getRandomValues(new Uint8Array(16));
    bytes[6] = (bytes[6] & 0x0f) | 0x40;
    bytes[8] = (bytes[8] & 0x3f) | 0x80;
    const hex = Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('');
    return [hex.slice(0, 8), hex.slice(8, 12), hex.slice(12, 16), hex.slice(16, 20), hex.slice(20)].join('-');
}

/* SECTIONS */

/**
 * Replace the content of `elem` with the markup in `html`, including its scripts.
 * The markup is parsed into a detached fragment first. The HTML parser marks the script
 * elements it creates there as never to be run, so each one is rebuilt with
 * scriptFromMarkup() before the fragment goes into `elem`. The rebuilt scripts run when
 * `elem` is in the document, or as soon as it is added to it.
 */
function setInnerHTML(elem, html) {
    const parsed = document.createElement('template');
    parsed.innerHTML = html;
    const content = document.importNode(parsed.content, true);
    content.querySelectorAll('script').forEach((script) => {
        script.replaceWith(scriptFromMarkup(script));
    });
    elem.replaceChildren(content);
}

/**
 * A new script element with the attributes and code of `script`.
 */
function scriptFromMarkup(script) {
    const rebuilt = document.createElement('script');
    script.getAttributeNames().forEach((name) => rebuilt.setAttribute(name, script.getAttribute(name)));
    rebuilt.textContent = script.textContent;
    return rebuilt;
}


// TODO: remove this from all individual plugins in future, as close (x) will be in the tab rather than inside the plugins itself
function removeSection(identifier) {
    $('#' + identifier).remove();
}

/**
 * Decode base64 text whose bytes are UTF-8. If the bytes are not valid UTF-8, the result is
 * one character per byte, as atob() returns it.
 * @param str {string} - base64 text
 * @returns {string} - the decoded text; '' for null or undefined
 */
function b64DecodeUnicode(str) {
    if (str === null || str === undefined) return '';
    const binary = atob(str);
    const bytes = Uint8Array.from(binary, (ch) => ch.charCodeAt(0));
    try {
        return new TextDecoder('utf-8', {fatal: true, ignoreBOM: true}).decode(bytes);
    } catch (e) {
        return binary;
    }
}
