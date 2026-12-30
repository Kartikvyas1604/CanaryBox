"use strict";

/* Benign module surface: the malicious TTP lives only in install.js
 * (postinstall).  Importing this package does nothing harmful. */

module.exports = {
  name: "npm-cred-stealer",
  disclosedFixture: true,
};
