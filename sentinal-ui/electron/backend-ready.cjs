// Waits for the backend to answer. A first start loads large Python libraries, so the
// limit is generous; a backend process that has exited ends the wait at once.
async function waitForBackend({ checkHealth, hasExited, delay, attempts = 180, onWait = () => {} }) {
  for (let attempt = 1; attempt <= attempts; attempt += 1) {
    if (await checkHealth()) return true;
    if (hasExited()) return false;
    onWait(attempt, attempts);
    await delay(1000);
  }
  return false;
}

module.exports = { waitForBackend };
