import {SettingsPage} from './settings.js';

async function request(path, method = 'GET', body) {
  const response = await fetch('./api/' + path, {
    method, cache: 'no-store', signal: AbortSignal.timeout(15000),
    headers: {'Content-Type': 'application/json', 'X-EnergyManager': '1'},
    body: JSON.stringify(body)
  });
  const result = await response.json();
  if (!response.ok) {
    const error = new Error(result.error || 'EnergyManager is unavailable.');
    error.fields = result.errors;
    throw error;
  }
  return result;
}

export async function mountRecovery(root, api, signal) {
  root.innerHTML = `<article class="card">
    <p class="muted">EnergyManager · Diagnostic mode</p>
    <h1>PostgreSQL unavailable</h1>
    <p class="error" data-error role="alert"></p>
    <p><strong>Hardware control is off.</strong> Planning, history and external actions are paused.</p>
    <p data-location></p>
    <button class="primary" data-retry type="button">Retry connection</button>
    <p data-status role="status">After recovery, turn hardware control on manually when ready.</p>
  </article>
  <h2>Settings</h2><section id="settings-panel" aria-label="EnergyManager settings"></section>`;
  const retry = root.querySelector('[data-retry]');
  const status = root.querySelector('[data-status]');
  const settings = new SettingsPage(root.querySelector('#settings-panel'), api, signal, true);
  const describe = result => {
    root.querySelector('[data-error]').textContent = result.error;
    const name = result.demo ? 'demo_postgres_dsn' : 'postgres_dsn';
    root.querySelector('[data-location]').textContent = result.addon
      ? 'Check ' + name + ' in the Home Assistant add-on configuration and verify the database is running.'
      : 'Check ENERGYMANAGER_' + name.toUpperCase() + ' and verify the database is running. Restart after changing the environment.';
    if (result.demo) status.textContent = 'Demo mode requires its own energymanager_demo database.';
  };
  retry.onclick = async () => {
    if (settings.dirty) {
      status.textContent = 'Save or discard your settings changes before reconnecting.';
      return;
    }
    retry.disabled = true;
    status.textContent = 'Checking PostgreSQL…';
    try {
      // Send the mutation once. Only read status while the app changes listeners.
      await api('database/retry', 'POST', {}).catch(() => null);
      const deadline = Date.now() + 15000;
      while (!signal.aborted && Date.now() < deadline) {
        await new Promise(resolve => setTimeout(resolve, 400));
        const result = await api('database').catch(() => null);
        if (signal.aborted) return;
        if (!result || result.retrying) continue;
        if (result.available) {
          window.location.reload();
          return;
        }
        describe(result);
        status.textContent = 'Still unavailable. Check the connection and try again.';
        return;
      }
    } finally {
      retry.disabled = false;
    }
    status.textContent = 'Could not confirm the connection. Reload to check the current status.';
  };
  const result = await api('database');
  if (result.credentials_locked) {
    root.querySelector('h1').textContent = 'Restore encrypted credentials';
    root.querySelector('h2').hidden = retry.hidden = true;
    const form = root.querySelector('#settings-panel');
    form.innerHTML = `<label>Recovery key <input type="password" autocomplete="off"></label>
      <button data-restore>Restore credentials</button>
      <p>Lost the key? You can start over and re-enter Google credentials. Saved measurements and calendars stay in PostgreSQL.</p>
      <button data-reset>Set up credentials again</button>`;
    const input = form.querySelector('input');
    const restore = async reset => {
      if (reset && !window.confirm('Discard the locked credentials and create a new key? This cannot be undone.')) return;
      const body = reset ? {action: 'reset', discard: true} : {action: 'recover', key: input.value};
      input.value = '';
      try {
        await api('settings/credentials', 'POST', body);
        form.hidden = true;
        status.textContent = 'Credentials updated. Reload EnergyManager to continue. Hardware control stays off.';
      } catch (error) {
        status.textContent = error.message;
      }
    };
    form.querySelector('[data-restore]').onclick = () => restore(false);
    form.querySelector('[data-reset]').onclick = () => restore(true);
    return;
  }
  if (result.available) {
    status.textContent = 'PostgreSQL is connected. Reload EnergyManager to continue.';
    retry.disabled = true;
    return;
  }
  describe(result);
  await settings.show();
}

const page = document.getElementById('database-recovery');
if (page) await mountRecovery(page, request, new AbortController().signal);
