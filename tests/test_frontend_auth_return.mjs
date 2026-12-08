import assert from "node:assert/strict";
import { loginReturnPath } from "../frontend/src/shared/auth/return-path.ts";
assert.equal(loginReturnPath({from:"/checkin?site=S3AI#details"}), "/checkin?site=S3AI#details");
assert.equal(loginReturnPath({from:"/pricing?site=S3AI#changes"}), "/pricing?site=S3AI#changes");
for (const from of ["https://evil.invalid", "//evil.invalid", "/\\evil.invalid", "/login", "/unknown", "/sites\n", null, 123]) assert.equal(loginReturnPath({from}), "/sites");
assert.equal(loginReturnPath(null), "/sites");
console.log("login return: retain route/query/hash, reject external redirects and login loops passed");
