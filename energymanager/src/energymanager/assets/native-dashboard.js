import {
  mountApplication
} from './application-view.js';
import {
  nativeLiveState
} from './native-live.js';
import {hasTextSelection} from './text-selection.js';
import {dashboardCache} from './dashboard-client.js';
import {historySources, genuineEntities} from './ha-history.js';

const runtimes = new Map();
const tripIntents = new Map();

export function generateDashboard(config, manifest, connection) {
  runtimes.set(connection.addon, connection);
  const tag = `energymanager-view-${manifest.version.replaceAll('.', '-').toLowerCase()}`;
  if (!customElements.get(tag)) customElements.define(tag, class extends HTMLElement {
    setConfig(value) {
      if (!['overview', 'ev', 'profiles', 'market', 'settings', 'diagnostics'].includes(value.view)) throw new Error('Unknown EnergyManager view');
      if (this.config && (this.config.view !== value.view || this.config.addon !== value.addon)) this.stop();
      this.config = value;
      this.start();
    }
    set hass(value) {
      const previous = this.currentHass;
      if (previous && (previous.connection !== value.connection || previous.user?.id !== value.user?.id ||
          previous.user?.is_admin !== value.user?.is_admin)) this.stop();
      this.currentHass = value;
      const entities = runtimes.get(this.config?.addon)?.manifest.entities;
      const phase = runtimes.get(this.config?.addon)?.manifest.phase_selector;
      const watched = !entities || this.config.view === 'settings' ? [] : this.config.view === 'ev' ? [entities.ev_soc, entities.ev_kw, entities.connected, phase] : Object.values(entities);
      if (watched.some(id => previous?.states[id] !== value.states[id]))
        this.controller?.updateLive();
      this.start();
    }
    connectedCallback() {
      this.start();
    }
    disconnectedCallback() {
      this.stop();
    }
    stop() {
      this.generation = (this.generation || 0) + 1;
      this.controller?.dispose();
      this.liveEvents?.abort();
      this.controller = null;
      this.setDiagnosticsAttention('');
    }
    setDiagnosticsAttention(tone) {
      // HA owns the navigation outside our card. Limit styling to this dashboard's shadow root.
      if (!tone) {
        this.tabStyle?.remove();
        this.tabStyle = null;
        return;
      }
      if (this.tabStyle?.dataset.tone === tone && this.tabStyle.isConnected) return;
      let root = this.getRootNode();
      while (root.host && root.host.localName !== 'hui-root') root = root.host.getRootNode();
      if (!root.host) return;
      const style = this.tabStyle ?? document.createElement('style');
      const icon = '[data-path="diagnostics"] ha-icon, ha-tab-group ha-icon[title="Diagnostics"]';
      style.dataset.tone = tone;
      style.textContent = tone === 'pending' ? `${icon} { color: #f59e0b; }` : `
        ${icon} { color: #ef4444; }
        @media (prefers-reduced-motion: no-preference) {
          ${icon} { animation: em-diagnostics-pulse 3s ease-in-out infinite; }
          @keyframes em-diagnostics-pulse { 50% { opacity: .58; } }
        }`;
      root.append(style);
      this.tabStyle = style;
    }
    getCardSize() {
      return this.config?.view === 'settings' ? 12 : 10;
    }
    getGridOptions() {
      return {
        columns: 'full',
        rows: 'auto'
      };
    }
    async start() {
      if (!this.isConnected || !this.config || !this.currentHass || this.controller || this.starting) return;
      this.starting = true;
      const generation = this.generation || 0;
      const runtime = runtimes.get(this.config.addon);
      const root = this.shadowRoot || this.attachShadow({
        mode: 'open'
      });
      try {
        if (!runtime) throw new Error('Open EnergyManager through its managed dashboard strategy');
        const manifest = runtime.manifest;
        if (this.currentHass.user && !this.currentHass.user.is_admin) throw new Error('EnergyManager requires an HA administrator');
        if (manifest.diagnostic) {
          const {mountRecovery} = await import('./recovery.js');
          if (!this.isConnected || generation !== (this.generation || 0)) return;
          root.innerHTML = `<link rel="stylesheet" href="${runtime.assets}style.css"><link rel="stylesheet" href="${runtime.assets}native-dashboard.css"><main></main>`;
          this.liveEvents = new AbortController();
          this.controller = {dispose() {}, updateLive() {}};
          await mountRecovery(root.querySelector('main'), runtime.request, this.liveEvents.signal);
          return;
        }
        const cache = dashboardCache(runtime, this.currentHass);
        if (!cache.markup) {
          const response = await fetch(runtime.assets + 'view.html', {
            credentials: 'same-origin', cache: 'no-store', signal: AbortSignal.timeout(15000)
          });
          if (!response.ok) throw new Error('EnergyManager interface changed or is unavailable. Reload this dashboard.');
          cache.markup = await response.text();
        }
        if (!this.isConnected || generation !== (this.generation || 0)) return;
        root.innerHTML = `<link rel="stylesheet" href="${runtime.assets}style.css"><link rel="stylesheet" href="${runtime.assets}native-dashboard.css"><p id="native-error" role="alert"></p>${cache.markup}`;
        let changed = false;
        const api = async (path, method, body) => {
          if (changed) throw new Error('EnergyManager was updated. Reload this dashboard.');
          const result = await runtime.request(path, method, body);
          if (path.split('?')[0] === 'state' && result.version !== manifest.version) {
            changed = true;
            throw new Error('EnergyManager was updated. Reload this dashboard.');
          }
          return result;
        };
        const pendingTrip = tripIntents.get(this.config.addon);
        const openTrip = this.config.view === 'ev' && pendingTrip && Date.now()-pendingTrip.at < 60000 ? pendingTrip : null;
        if (this.config.view === 'ev') tripIntents.delete(this.config.addon);
        const controller = await mountApplication(root, {
          native: true,
          cache,
          entities: manifest.entities,
          historySources: manifest.history_sources,
          downloadUrl: path => `${runtime.base}api/${path}`,
          page: this.config.view,
          openTrip,
          setDiagnosticsAttention: tone => {
            if (this.isConnected && generation === (this.generation || 0)) this.setDiagnosticsAttention(tone);
          },
          api,
          navigate: (name, intent) => {
            if (intent) tripIntents.set(this.config.addon, {...intent,at:Date.now()});
            else if (name !== 'ev') tripIntents.delete(this.config.addon);
            const dashboard = location.pathname.split('/').filter(Boolean)[0];
            history.pushState(null, '', `/${dashboard}/${name}`);
            window.dispatchEvent(new Event('location-changed'));
          },
          liveState: state => nativeLiveState(state, this.currentHass, manifest)
        });
        if (!this.isConnected || generation !== (this.generation || 0)) controller.dispose();
        else {
          this.controller = controller;
          this.liveEvents = new AbortController();
          const moreInfo = entityId => this.dispatchEvent(new CustomEvent('hass-more-info', {
            bubbles: true,
            composed: true,
            detail: {entityId}
          }));
          const openHistory = (ids, label = 'Source histories') => {
            if (!ids.length) return;
            if (ids.length === 1) {
              moreInfo(ids[0]);
              return;
            }
            const body = root.querySelector('#detail-body');
            body.replaceChildren();
            const title = document.createElement('h2');
            title.textContent = label;
            body.append(title);
            for (const id of ids) {
              const button = document.createElement('button');
              button.textContent = this.currentHass.states[id]?.attributes.friendly_name || id;
              button.onclick = () => {
                root.querySelector('#detail-dialog').close();
                moreInfo(id);
              };
              body.append(button);
            }
            root.querySelector('#detail-dialog').showModal();
          };
          root.addEventListener('click', event => {
            if (manifest.demo || hasTextSelection(root) || event.target.closest('[data-history-unavailable]')) return;
            const entity = event.target.closest('[data-entity-key]');
            if (entity) {
              const id = manifest.entities[entity.dataset.entityKey];
              if (id) moreInfo(id);
              return;
            }
            const sources = event.target.closest('[data-ha-entities]');
            if (sources) { openHistory(genuineEntities(sources.dataset.haEntities.split(' '))); return; }
            const card = event.target.closest('[data-live]');
            if (card?.getAttribute('role') === 'group') openHistory(historySources(card.dataset.live, manifest.entities, manifest.history_sources));
          }, {
            signal: this.liveEvents.signal
          });
          root.addEventListener('keydown', event => {
            if (event.target.matches('[data-live]') && ['Enter', ' '].includes(event.key)) {
              event.preventDefault();
              event.target.click();
            }
          }, {
            signal: this.liveEvents.signal
          });
        }
      } catch (error) {
        root.textContent = error.message;
      } finally {
        this.starting = false;
        if (this.isConnected && generation !== (this.generation || 0)) this.start();
      }
    }
  });
  const view = (name, path, icon) => {
    const cards = [{
      type: `custom:${tag}`,
      addon: connection.addon,
      view: path,
      grid_options: {
        columns: 'full'
      }
    }];
    const sections = [];
    sections.push({
      type: 'grid',
      column_span: 3,
      cards
    });
    return {
      title: name,
      path,
      icon,
      type: 'sections',
      max_columns: 3,
      sections
    };
  };
  return {
    title: config.title || 'EnergyManager',
    views: manifest.diagnostic ? [view('Database', 'diagnostics', 'mdi:database-alert')] : [
      view('Overview', 'overview', 'mdi:home-lightning-bolt'),
      view('EV', 'ev', 'mdi:car-electric'), view('Appliances', 'profiles', 'mdi:washing-machine'), view('Market', 'market', 'mdi:chart-line'),
      view('Diagnostics', 'diagnostics', 'mdi:database-export'), view('Settings', 'settings', 'mdi:cog')
    ]
  };
}
