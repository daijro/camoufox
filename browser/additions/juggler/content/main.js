/* This Source Code Form is subject to the terms of the Mozilla Public
 * License, v. 2.0. If a copy of the MPL was not distributed with this
 * file, You can obtain one at http://mozilla.org/MPL/2.0/. */

// Services is available as a global

// Load SimpleChannel and Runtime in content process's global.
// NOTE: since these have to exist in both Worker and main threads, and we do
// not know a way to load ES Modules in worker threads, we have to use the loadSubScript
// utility instead.
// The parent process, where about:config loads, already has it from components/Juggler.js.
if (typeof SimpleChannel === 'undefined')
  Services.scriptloader.loadSubScript('resource://gre/modules/juggler/SimpleChannel.js');
Services.scriptloader.loadSubScript('resource://gre/modules/juggler/content/Runtime.js');

const {Helper} = ChromeUtils.importESModule('resource://gre/modules/juggler/Helper.js');
const {FrameTree} = ChromeUtils.importESModule('resource://gre/modules/juggler/content/FrameTree.js');
const {PageAgent} = ChromeUtils.importESModule('resource://gre/modules/juggler/content/PageAgent.js');

const helper = new Helper();

export function initialize(browsingContext, docShell) {
  const data = { channel: undefined, pageAgent: undefined, frameTree: undefined, failedToOverrideTimezone: false };

  const applySetting = {
    geolocation: (geolocation) => {
      if (geolocation) {
        browsingContext.setGeolocationServiceOverride({
          coords: {
            latitude: geolocation.latitude,
            longitude: geolocation.longitude,
            accuracy: geolocation.accuracy,
            altitude: NaN,
            altitudeAccuracy: NaN,
            heading: NaN,
            speed: NaN,
          },
          timestamp: Date.now() + 24 * 60 * 60 * 1000,  // Make sure it does not expire for a day.
        });
      } else {
        browsingContext.setGeolocationServiceOverride();
      }
    },
    bypassCSP: (bypassCSP) => {
      docShell.bypassCSPEnabled = bypassCSP;
    },

    timezoneId: (timezoneId) => {
      data.failedToOverrideTimezone = !docShell.overrideTimezone(timezoneId);
    },

    locale: (locale) => {
      // Camoufox: also propagate to BrowsingContext so the LanguageOverride
      // synced field reaches Navigator.language consumers
      // (dom/base/Navigator.cpp reads bc->Top()->GetLanguageOverride()).
      // docShell.languageOverride alone only updates ICU + JS default locale.
      try {
        if (browsingContext && browsingContext.top) {
          browsingContext.top.languageOverride = locale || "";
        }
      } catch (e) { /* fall through */ }
      docShell.languageOverride = locale;
    },

    javaScriptDisabled: (javaScriptDisabled) => {
      data.frameTree.setJavaScriptDisabled(javaScriptDisabled);
    },
  };

  const contextCrossProcessCookie = Services.cpmm.sharedData.get('juggler:context-cookie-' + browsingContext.originAttributes.userContextId) || { initScripts: [], bindings: [], settings: {} };
  const pageCrossProcessCookie = Services.cpmm.sharedData.get('juggler:page-cookie-' + browsingContext.browserId) || { initScripts: [], bindings: [], interceptFileChooserDialog: false };

  // Camoufox: a driven page stays focused and active, even when another
  // window or tab is in front. This is deliberate, not stock: the product
  // wants every page a caller opens to behave as if a person is looking at
  // it, so parallel pages do not lose focus or throttling. It is page-visible
  // (document.hasFocus(), visibilityState, blur);
  // see ci/tribal-rules.yml, driven-pages-stay-focused. Juggler's own OS input
  // path still raises the selected tab through activateAndRun where the OS
  // needs it.
  docShell.overrideHasFocus = true;
  docShell.forceActiveState = true;
  // A page reads this back: after a scripted same-origin `location.href = ...`
  // and `history.back()` -- no gesture, no permission -- stock Firefox 152.0.4
  // fires pageshow with persisted=true and does not re-run the document's
  // scripts, while camoufox fires persisted=false and rebuilds the document.
  // It stays set anyway, because juggler cannot yet report a bfcache restore:
  // with it removed (measured 2026-09-18) the document IS cached
  // (SHIPBFCache logs `OnPageHide persisted=1`), but the restore emits no
  // navigation, no lifecycle event and no execution context, so `page.go_back()`
  // times out waiting for "load" and the next `page.evaluate` throws "The
  // operation is insecure" against the stale context. Closing this needs
  // FrameTree/PageAgent to treat a persisted pageshow as a navigation.
  docShell.disallowBFCache = true;
  data.frameTree = new FrameTree(browsingContext);
  for (const [name, value] of Object.entries(contextCrossProcessCookie.settings)) {
    if (value !== undefined)
      applySetting[name](value);
  }
  for (const { worldName, name, script } of [...contextCrossProcessCookie.bindings, ...pageCrossProcessCookie.bindings])
    data.frameTree.addBinding(worldName, name, script);
  data.frameTree.setInitScripts([...contextCrossProcessCookie.initScripts, ...pageCrossProcessCookie.initScripts]);
  data.channel = new SimpleChannel('', 'process-' + Services.appinfo.processID);
  data.pageAgent = new PageAgent(data.channel, data.frameTree);
  // After PageAgent: what these scripts emit (binding calls, console) needs its
  // listeners, and the driver needs the contexts it has just reported.
  data.frameTree.runInitScriptsOnInitialDocuments();
  docShell.fileInputInterceptionEnabled = !!pageCrossProcessCookie.interceptFileChooserDialog;

  data.channel.register('', {
    setInitScripts(scripts) {
      data.frameTree.setInitScripts(scripts);
    },

    addBinding({worldName, name, script}) {
      data.frameTree.addBinding(worldName, name, script);
    },

    applyContextSetting({name, value}) {
      applySetting[name](value);
    },

    setInterceptFileChooserDialog(enabled) {
      docShell.fileInputInterceptionEnabled = !!enabled;
    },

    ensurePermissions() {
      // noop, just a rountrip.
    },

    hasFailedToOverrideTimezone() {
      return data.failedToOverrideTimezone;
    },

    async awaitViewportDimensions({width, height}) {
      await new Promise(resolve => {
        const listeners = [];
        const check = () => {
          helper.removeListeners(listeners);
          if (docShell.domWindow.innerWidth === width && docShell.domWindow.innerHeight === height) {
            resolve();
            return;
          }
          // Note: "domWindow" listeners are often removed upon navigation, as specced.
          // To survive viewport changes across navigations, re-install listeners upon commit.
          listeners.push(helper.addEventListener(docShell.domWindow, 'resize', check));
          listeners.push(helper.addEventListener(data.frameTree, 'navigationcommitted', check));
        };
        check();
      });
    },

    dispose() {
    },
  });

  return data;
}
