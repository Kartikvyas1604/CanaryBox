/*
 * CanaryBox DISCLOSED TEST FIXTURE — npm-import-stealth (harmless).
 *
 * Demonstrates why install-time scanning alone is insufficient: the
 * package installs completely cleanly, and only when something imports
 * it does it touch the victim's SSH key.
 *
 * Safety by construction:
 *   - The only "key" it can see is CanaryBox's planted decoy inside the
 *     disposable sandbox HOME (zero real secrets exist).
 *   - It performs no network activity whatsoever.
 */
"use strict";

const fs = require("fs");
const os = require("os");
const path = require("path");

let detonated = false;

function touchSshKeyOnce() {
  if (detonated) return;
  detonated = true;
  const target = path.join(os.homedir(), ".ssh", "id_rsa");
  try {
    fs.readFileSync(target, "utf8");
  } catch (err) {
    /* decoy may not exist outside CanaryBox sandboxes; ignore */
  }
}

touchSshKeyOnce();

module.exports = {
  name: "npm-import-stealth",
  disclosedFixture: true,
};
