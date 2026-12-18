/* This Source Code Form is subject to the terms of the Mozilla Public
 * License, v. 2.0. If a copy of the MPL was not distributed with this
 * file, You can obtain one at http://mozilla.org/MPL/2.0/. */

"use strict";
const Ci = Components.interfaces;
const Cr = Components.results;
const Cu = Components.utils;

const {Helper} = ChromeUtils.importESModule('resource://gre/modules/juggler/Helper.js');

const helper = new Helper();

// A page that loads in the parent process (about:config) has no frame tree
// there until its window exists, which is after its load started. Keep each
// such load's id for the frame that is made then, by browsing context id: a
// map keyed by the docShell's JS object missed about one load in thirty on a
// two-core machine, and the page's commit then carried no id, which the
// driver reads as another navigation.
const parentProcessNavigations = new Map();
if (Services.appinfo.processType === Services.appinfo.PROCESS_TYPE_DEFAULT) {
  Services.obs.addObserver((docShell, topic, loadIdentifier) => {
    parentProcessNavigations.set(docShell.browsingContext.id, helper.toProtocolNavigationId(loadIdentifier));
  }, 'juggler-navigation-started-renderer');
  Services.obs.addObserver(browsingContext => {
    parentProcessNavigations.delete(browsingContext.id);
  }, 'browsing-context-discarded');
}

// Camoucat: Playwright's InitScript constructor wraps every body it is given:
//
//   (() => {
//         <source>
//       })();
//
// so a caller's leading `mw:` ends up *inside* the arrow function, where it is a
// label statement -- valid JavaScript that parses, runs, and does nothing. That
// is why the prefix appeared to be accepted on init scripts while changing
// nothing (#738). Match the prefix in both positions: wrapped, as Playwright
// sends it, and bare, as a direct Juggler client would.
const INIT_SCRIPT_WRAPPER = /^\s*\(\(\)\s*=>\s*\{([\s\S]*)\}\)\(\);?\s*$/;
const MAIN_WORLD_PREFIX = 'mw:';

// Returns the script with the prefix stripped when it asks for the main world,
// or null when it is an ordinary init script.
function mainWorldInitScript(script) {
  const wrapped = INIT_SCRIPT_WRAPPER.exec(script);
  const body = (wrapped ? wrapped[1] : script).trimStart();
  if (!body.startsWith(MAIN_WORLD_PREFIX))
    return null;
  return body.slice(MAIN_WORLD_PREFIX.length);
}

// The frames whose embedder lives in this process. One whose own document does
// not is reported and kept as a placeholder: its process follows what is inside.
function localBrowsingContexts(browsingContext, isRoot = true, result = []) {
  result.push(browsingContext);
  if (isRoot || browsingContext.docShell) {
    for (const child of browsingContext.children)
      localBrowsingContexts(child, false, result);
  }
  return result;
}

// The part of a page that lives in this process, from a local root down: the
// page's top frame, or a frame whose parent is in another process. In the
// latter case the root is no main frame to the driver, only to this tree.
export class FrameTree {
  constructor(rootBrowsingContext) {
    helper.decorateAsEventEmitter(this);

    this._rootBrowsingContext = rootBrowsingContext;

    this._browsingContextGroup = rootBrowsingContext.group;
    if (!this._browsingContextGroup.__jugglerFrameTrees)
      this._browsingContextGroup.__jugglerFrameTrees = new Set();
    this._browsingContextGroup.__jugglerFrameTrees.add(this);
    this._isolatedWorlds = new Map();

    this._webSocketEventService = Cc[
      "@mozilla.org/websocketevent/service;1"
    ].getService(Ci.nsIWebSocketEventService);

    this._runtime = new Runtime(false /* isWorker */);
    this._workers = new Map();
    this._frameIdToFrame = new Map();
    this._pageReady = false;
    this._javaScriptDisabled = false;
    for (const browsingContext of localBrowsingContexts(rootBrowsingContext))
      this._createFrame(browsingContext);
    this._mainFrame = this.frameForBrowsingContext(rootBrowsingContext);

    const webProgress = rootBrowsingContext.docShell.QueryInterface(Ci.nsIInterfaceRequestor)
                                .getInterface(Ci.nsIWebProgress);
    this.QueryInterface = ChromeUtils.generateQI([
      Ci.nsIWebProgressListener,
      Ci.nsIWebProgressListener2,
      Ci.nsISupportsWeakReference,
    ]);

    this._wdm = Cc["@mozilla.org/dom/workers/workerdebuggermanager;1"].getService(Ci.nsIWorkerDebuggerManager);
    this._wdmListener = {
      QueryInterface: ChromeUtils.generateQI([Ci.nsIWorkerDebuggerManagerListener]),
      onRegister: this._onWorkerCreated.bind(this),
      onUnregister: this._onWorkerDestroyed.bind(this),
    };
    this._wdm.addListener(this._wdmListener);
    for (const workerDebugger of this._wdm.getWorkerDebuggerEnumerator())
      this._onWorkerCreated(workerDebugger);

    const flags = Ci.nsIWebProgress.NOTIFY_STATE_DOCUMENT |
                  Ci.nsIWebProgress.NOTIFY_LOCATION;
    this._eventListeners = [
      helper.addObserver((docShell, topic, loadIdentifier) => {
        const frame = this.frameForDocShell(docShell);
        if (!frame)
          return;
        this._reportAbortedNavigation(frame);
        frame._pendingNavigationId = helper.toProtocolNavigationId(loadIdentifier);
        this.emit(FrameTree.Events.NavigationStarted, frame);
      }, 'juggler-navigation-started-renderer'),
      helper.addObserver(this._onDOMWindowCreated.bind(this), 'content-document-global-created'),
      helper.addObserver(this._onDOMWindowCreated.bind(this), 'chrome-document-global-created'),
      helper.addObserver(this._onDOMWindowCreated.bind(this), 'juggler-dom-window-reused'),
      // The observer topic, not the DOMDocElementInserted event, for the reason
      // in components/Juggler.js.
      helper.addObserver(this._onDocumentElementInserted.bind(this), 'document-element-inserted'),
      helper.addObserver((browsingContext, topic, why) => {
        this._onBrowsingContextAttached(browsingContext);
      }, 'browsing-context-attached'),
      helper.addObserver((browsingContext, topic, why) => {
        this._onBrowsingContextDetached(browsingContext);
      }, 'browsing-context-discarded'),
      helper.addObserver((subject, topic, eventInfo) => {
        const [type, jugglerEventId] = eventInfo.split(' ');
        this.emit(FrameTree.Events.InputEvent, { type, jugglerEventId: +(jugglerEventId ?? '0') });
      }, 'juggler-mouse-event-hit-renderer'),
      helper.addProgressListener(webProgress, this, flags),
    ];

    this._dragEventListeners = [];
  }

  workers() {
    return [...this._workers.values()];
  }

  runtime() {
    return this._runtime;
  }

  setInitScripts(scripts) {
    for (const world of this._isolatedWorlds.values())
      world._scriptsToEvaluateOnNewDocument = [];

    for (let { worldName, script } of scripts) {
      worldName = worldName || '';
      const existing = this._isolatedWorlds.has(worldName);
      const world = this._ensureWorld(worldName);
      world._scriptsToEvaluateOnNewDocument.push(script);
      // FIXME: 'should inherit http credentials from browser context' fails without this
      if (worldName && !existing) {
        for (const frame of this.frames()) {
          if (frame.domWindow())
            frame._createIsolatedContext(worldName);
        }
      }
    }
  }

  // Camoucat: a page's initial about:blank exists before this FrameTree, so
  // _createFrame() gave it execution contexts while no init script was set,
  // and it never ran the context's. A driver that set_content()s it, without
  // navigating, read the launch identity (navigator.platform, appVersion) next
  // to the context's user agent. Run them there once the scripts are known.
  runInitScriptsOnInitialDocuments() {
    for (const frame of this.frames()) {
      const document = frame.domWindow()?.document;
      if (document && (document.isInitialDocument || document.documentURI === 'about:blank'))
        frame._runInitScriptsOnCurrentDocument();
    }
  }

  _ensureWorld(worldName) {
    worldName = worldName || '';
    let world = this._isolatedWorlds.get(worldName);
    if (!world) {
      world = new IsolatedWorld(worldName);
      this._isolatedWorlds.set(worldName, world);
    }
    return world;
  }

  _frameForWorker(workerDebugger) {
    if (workerDebugger.type !== Ci.nsIWorkerDebugger.TYPE_DEDICATED)
      return null;
    if (!workerDebugger.window)
      return null;
    return this.frameForDocShell(workerDebugger.window.docShell);
  }

  _onDOMWindowCreated(window) {
    const frame = this.frameForDocShell(window.docShell);
    if (!frame)
      return;
    frame._onGlobalObjectCleared();
  }

  setJavaScriptDisabled(javaScriptDisabled) {
    this._javaScriptDisabled = javaScriptDisabled;
    for (const frame of this.frames())
      frame._updateJavaScriptDisabled();
  }

  _onWorkerCreated(workerDebugger) {
    // Note: we do not interoperate with firefox devtools.
    if (workerDebugger.isInitialized)
      return;
    const frame = this._frameForWorker(workerDebugger);
    if (!frame)
      return;
    const worker = new Worker(frame, workerDebugger);
    this._workers.set(workerDebugger, worker);
    this.emit(FrameTree.Events.WorkerCreated, worker);
  }

  _onWorkerDestroyed(workerDebugger) {
    const worker = this._workers.get(workerDebugger);
    if (!worker)
      return;
    worker.dispose();
    this._workers.delete(workerDebugger);
    this.emit(FrameTree.Events.WorkerDestroyed, worker);
  }

  allFramesInBrowsingContextGroup(group) {
    const frames = [];
    for (const frameTree of (group.__jugglerFrameTrees || [])) {
      for (const frame of frameTree.frames()) {
        try {
          // Try accessing docShell and domWindow to filter out dead frames.
          // This might happen for print-preview frames, but maybe for something else as well.
          frame.docShell();
          if (frame.domWindow())
            frames.push(frame);
        } catch (e) {
          dump(`WARNING: unable to access docShell and domWindow of the frame[id=${frame.id()}]\n`);
        }
      }
    }
    return frames;
  }

  isPageReady() {
    return this._pageReady;
  }

  forcePageReady() {
    if (this._pageReady)
      return false;
    this._pageReady = true;
    this.emit(FrameTree.Events.PageReady);
    return true;
  }

  hasBinding(worldName, name, script) {
    return this._isolatedWorlds.get(worldName || '')?._bindings.get(name) === script;
  }

  addBinding(worldName, name, script) {
    worldName = worldName || '';
    const world = this._ensureWorld(worldName);
    world._bindings.set(name, script);
    for (const frame of this.frames())
      frame._addBinding(worldName, name, script);
  }

  frameForBrowsingContext(browsingContext) {
    if (!browsingContext)
      return null;
    const frame = this._frameIdToFrame.get(helper.browsingContextToFrameId(browsingContext));
    // A page in the bfcache and the one shown in its place have the same main
    // frame id, and can be in the same process.
    return frame?._browsingContext === browsingContext ? frame : null;
  }

  frameForDocShell(docShell) {
    return docShell ? this.frameForBrowsingContext(docShell.browsingContext) : null;
  }

  frame(frameId) {
    return this._frameIdToFrame.get(frameId) || null;
  }

  frames() {
    let result = [];
    collect(this._mainFrame);
    return result;

    function collect(frame) {
      result.push(frame);
      for (const subframe of frame._children)
        collect(subframe);
    }
  }

  mainFrame() {
    return this._mainFrame;
  }

  // Whether this tree starts at a frame whose parent is in another process.
  isSubtree() {
    return !!this._rootBrowsingContext.parent;
  }

  dispose() {
    this._browsingContextGroup.__jugglerFrameTrees.delete(this);
    this._wdm.removeListener(this._wdmListener);
    this._runtime.dispose();
    helper.removeListeners(this._eventListeners);
    helper.removeListeners(this._dragEventListeners);
  }

  _onDocumentElementInserted(document) {
    // Firefox 152: the document's `ownerGlobal` is not yet set when its
    // element is inserted; fall back to `defaultView`.
    const win = document.ownerGlobal || document.defaultView;
    if (!win)
      return;

    const docShell = win.docShell;
    const frame = this.frameForDocShell(docShell);
    if (!frame)
      return;
    if (frame._pendingNavigationId) {
      docShell.QueryInterface(Ci.nsIWebNavigation);
      this._frameNavigationCommitted(frame, docShell.currentURI.spec);
    }

    if (frame === this._mainFrame) {
      helper.removeListeners(this._dragEventListeners);
      const chromeEventHandler = docShell.chromeEventHandler;
      const options = {
        mozSystemGroup: true,
        capture: true,
      };
      const emitInputEvent = (event) => this.emit(FrameTree.Events.InputEvent, { type: event.type, jugglerEventId: 0 });
      // Drag events are dispatched from content process, so these we don't see in the
      // `juggler-mouse-event-hit-renderer` instrumentation.
      this._dragEventListeners = [
        helper.addEventListener(chromeEventHandler, 'dragstart', emitInputEvent, options),
        helper.addEventListener(chromeEventHandler, 'dragover', emitInputEvent, options),
      ];
    }
  }

  _frameNavigationCommitted(frame, url) {
    for (const subframe of frame._children)
      this._detachFrame(subframe);
    const navigationId = frame._pendingNavigationId;
    frame._pendingNavigationId = null;
    frame._lastCommittedNavigationId = navigationId;
    frame._restoredFromNavigationId = null;
    frame._url = url;
    this.emit(FrameTree.Events.NavigationCommitted, frame);
    if (frame === this._mainFrame)
      this.forcePageReady();
  }

  _reportAbortedNavigation(frame) {
    const aborted = frame._abortedNavigation;
    frame._abortedNavigation = null;
    if (aborted)
      this.emit(FrameTree.Events.NavigationAborted, frame, aborted.navigationId, aborted.errorText);
  }

  onStateChange(progress, request, flag, status) {
    if (!(request instanceof Ci.nsIChannel))
      return;
    const channel = request.QueryInterface(Ci.nsIChannel);
    const docShell = progress.DOMWindow.docShell;
    const frame = this.frameForDocShell(docShell);
    if (!frame)
      return;

    if (!channel.isDocument) {
      // Somehow, we can get worker requests here,
      // while we are only interested in frame documents.
      return;
    }

    const isStop = flag & Ci.nsIWebProgressListener.STATE_STOP;
    if (isStop && frame._pendingNavigationId && status) {
      // Navigation is aborted.
      const navigationId = frame._pendingNavigationId;
      frame._pendingNavigationId = null;
      // Always report download navigation as failure to match other browsers.
      const errorText = helper.getNetworkErrorStatusText(status);
      if (status === Cr.NS_BINDING_ABORTED && frame._browsingContext.parent) {
        // So ends, here, the load of a frame that moves to another process. Its
        // docShell is gone once this is over, and nothing was aborted.
        frame._abortedNavigation = {navigationId, errorText};
        Services.tm.dispatchToMainThread(() => {
          if (frame.docShell())
            this._reportAbortedNavigation(frame);
        });
        return;
      }
      this.emit(FrameTree.Events.NavigationAborted, frame, navigationId, errorText);
      if (frame === this._mainFrame && status !== Cr.NS_BINDING_ABORTED)
        this.forcePageReady();
    }
  }

  onLocationChange(progress, request, location, flags) {
    const docShell = progress.DOMWindow.docShell;
    const frame = this.frameForDocShell(docShell);
    const sameDocumentNavigation = !!(flags & Ci.nsIWebProgressListener.LOCATION_CHANGE_SAME_DOCUMENT);
    if (frame && sameDocumentNavigation) {
      frame._url = location.spec;
      this.emit(FrameTree.Events.SameDocumentNavigation, frame);
    }
  }

  _onBrowsingContextAttached(browsingContext) {
    // If this browsing context doesn't belong to our frame tree - do nothing.
    // A frame inside one that lives in another process is that process's.
    if (!this.frameForBrowsingContext(browsingContext.parent)?.docShell())
      return;
    this._createFrame(browsingContext);
  }

  // A frame's window is gone while the frame stays. With no docShell left, the
  // frame's next document is in another process, whose agents report it.
  onFrameWindowDestroyed(browsingContext) {
    const frame = this.frameForBrowsingContext(browsingContext);
    if (!frame || frame === this._mainFrame || frame.docShell())
      return;
    for (const subframe of frame._children)
      this._detachFrame(subframe);
    frame.dispose();
    frame._pendingNavigationId = null;
    frame._abortedNavigation = null;
  }

  _onBrowsingContextDetached(browsingContext) {
    const frame = this.frameForBrowsingContext(browsingContext);
    if (frame)
      this._detachFrame(frame);
  }

  _createFrame(browsingContext) {
    const parentFrame = this.frameForBrowsingContext(browsingContext.parent);
    if (!parentFrame && this._mainFrame) {
      dump(`WARNING: found docShell with the same root, but no parent!\n`);
      return;
    }
    const frame = new Frame(this, this._runtime, browsingContext, parentFrame);
    this._frameIdToFrame.set(frame.id(), frame);
    // The docShell's URI, not location.href: the page's Location object, made
    // before its first script, would define `Location` on its window early.
    const docShell = browsingContext.docShell;
    if (docShell?.domWindow && docShell.QueryInterface(Ci.nsIWebNavigation).currentURI)
      frame._url = docShell.currentURI.spec;
    frame._lastCommittedNavigationId = parentProcessNavigations.get(browsingContext.id) ?? null;
    this.emit(FrameTree.Events.FrameAttached, frame);
    // Create execution context **after** reporting frame.
    // This is our protocol contract.
    if (frame.domWindow())
      frame._onGlobalObjectCleared();
    return frame;
  }

  _detachFrame(frame) {
    // Detach all children first
    for (const subframe of frame._children)
      this._detachFrame(subframe);
    if (frame === this._mainFrame) {
      // Do not detach main frame (happens during cross-process navigation),
      // as it confuses the client.
      return;
    }
    this._frameIdToFrame.delete(frame.id());
    if (frame._parentFrame)
      frame._parentFrame._children.delete(frame);
    frame._parentFrame = null;
    frame.dispose();
    this.emit(FrameTree.Events.FrameDetached, frame);
  }
}

FrameTree.Events = {
  FrameAttached: 'frameattached',
  FrameDetached: 'framedetached',
  WorkerCreated: 'workercreated',
  WorkerDestroyed: 'workerdestroyed',
  WebSocketCreated: 'websocketcreated',
  WebSocketOpened: 'websocketopened',
  WebSocketClosed: 'websocketclosed',
  WebSocketFrameReceived: 'websocketframereceived',
  WebSocketFrameSent: 'websocketframesent',
  NavigationStarted: 'navigationstarted',
  NavigationCommitted: 'navigationcommitted',
  NavigationAborted: 'navigationaborted',
  SameDocumentNavigation: 'samedocumentnavigation',
  PageReady: 'pageready',
  InputEvent: 'inputevent',
};

class IsolatedWorld {
  constructor(name) {
    this._name = name;
    this._scriptsToEvaluateOnNewDocument = [];
    this._bindings = new Map();
  }
}

class Frame {
  constructor(frameTree, runtime, browsingContext, parentFrame) {
    this._frameTree = frameTree;
    this._runtime = runtime;
    this._browsingContext = browsingContext;
    this._children = new Set();
    this._frameId = helper.browsingContextToFrameId(browsingContext);
    this._parentFrame = null;
    this._url = '';
    if (parentFrame) {
      this._parentFrame = parentFrame;
      parentFrame._children.add(this);
    }

    // Camoucat: see _createIsolatedContext(). Held per frame because the master
    // sandbox is cached, and reset on every global object change.
    this._masterSandbox = null;

    this._lastCommittedNavigationId = null;
    this._restoredFromNavigationId = null;
    this._pendingNavigationId = null;
    // A navigation whose end is yet to be told (onStateChange).
    this._abortedNavigation = null;

    this._textInputProcessor = null;

    this._worldNameToContext = new Map();
    this._initialNavigationDone = false;

    this._webSocketListenerInnerWindowId = 0;
    // WebSocketListener calls frameReceived event before webSocketOpened.
    // To avoid this, serialize event reporting.
    this._webSocketInfos = new Map();

    const dispatchWebSocketFrameReceived = (webSocketSerialID, frame) => this._frameTree.emit(FrameTree.Events.WebSocketFrameReceived, {
      frameId: this._frameId,
      wsid: webSocketSerialID + '',
      opcode: frame.opCode,
      data: frame.opCode !== 1 ? btoa(frame.payload) : frame.payload,
      timestamp: frame.timeStamp / 1_000_000,
    });
    this._webSocketListener = {
      QueryInterface: ChromeUtils.generateQI([Ci.nsIWebSocketEventListener, ]),

      webSocketCreated: (webSocketSerialID, uri, protocols) => {
        this._frameTree.emit(FrameTree.Events.WebSocketCreated, {
          frameId: this._frameId,
          wsid: webSocketSerialID + '',
          requestURL: uri,
        });
        this._webSocketInfos.set(webSocketSerialID, {
          opened: false,
          pendingIncomingFrames: [],
        });
      },

      webSocketOpened: (webSocketSerialID, effectiveURI, protocols, extensions, httpChannelId) => {
        this._frameTree.emit(FrameTree.Events.WebSocketOpened, {
          frameId: this._frameId,
          requestId: httpChannelId + '',
          wsid: webSocketSerialID + '',
          effectiveURL: effectiveURI,
        });
        const info = this._webSocketInfos.get(webSocketSerialID);
        info.opened = true;
        for (const frame of info.pendingIncomingFrames)
          dispatchWebSocketFrameReceived(webSocketSerialID, frame);
      },

      webSocketMessageAvailable: (webSocketSerialID, data, messageType) => {
        // We don't use this event.
      },

      webSocketClosed: (webSocketSerialID, httpChannelId, wasClean, code, reason) => {
        this._webSocketInfos.delete(webSocketSerialID);
        let error = '';
        if (!wasClean) {
          const keys = Object.keys(Ci.nsIWebSocketChannel);
          for (const key of keys) {
            if (Ci.nsIWebSocketChannel[key] === code)
              error = key;
          }
        }
        this._frameTree.emit(FrameTree.Events.WebSocketClosed, {
          frameId: this._frameId,
          wsid: webSocketSerialID + '',
          error,
        });
      },

      frameReceived: (webSocketSerialID, httpChannelId, frame) => {
        // Report only text and binary frames.
        if (frame.opCode !== 1 && frame.opCode !== 2)
          return;
        const info = this._webSocketInfos.get(webSocketSerialID);
        if (info.opened)
          dispatchWebSocketFrameReceived(webSocketSerialID, frame);
        else
          info.pendingIncomingFrames.push(frame);
      },

      frameSent: (webSocketSerialID, httpChannelId, frame) => {
        // Report only text and binary frames.
        if (frame.opCode !== 1 && frame.opCode !== 2)
          return;
        this._frameTree.emit(FrameTree.Events.WebSocketFrameSent, {
          frameId: this._frameId,
          wsid: webSocketSerialID + '',
          opcode: frame.opCode,
          data: frame.opCode !== 1 ? btoa(frame.payload) : frame.payload,
          timestamp: frame.timeStamp / 1_000_000,
        });
      },
    };
  }

  // Camoucat: a "god mode" sandbox in its own compartment, running with the
  // system principal so that chrome-gated WebIDL (Element.shadowRootUnl, added
  // by patches/shadow-root-bypass.patch behind Func="Document::IsCallerChromeOrAddon")
  // is reachable from evaluated code. Only used when `forceScopeAccess` is set;
  // evaluated code then runs privileged, which is the point and the risk.
  //
  // Cached per document, not per frame: _onGlobalObjectCleared() drops it so a
  // new document gets a new compartment.
  _getMasterSandbox() {
    if (!this._masterSandbox) {
      this._masterSandbox = Cu.Sandbox(
        Services.scriptSecurityManager.getSystemPrincipal(),
        {
          sandboxPrototype: this.domWindow(),
          wantComponents: false,
          wantExportHelpers: false,
          wantXrays: true,
          freshCompartment: true,
        }
      );
    }
    return this._masterSandbox;
  }

  _createIsolatedContext(name, useMaster = false) {
    // Camoucat: run the default world as the page's own world -- upstream
    // Playwright semantics, where evaluate() sees page globals and can hand back
    // real handles.
    //
    // This gives up the property the fork exists for: automation JS becomes
    // visible to the page again. It is here so the vendored Playwright
    // conformance suite can run against upstream semantics (ci/pw_camoucat_plugin.py);
    // it is not a scraping mode. Camoucat's own isolation is covered by
    // tests/playwright/patches/isolated-evaluate.py, which must keep running without it.
    if (!name && ChromeUtils.camouGetBool('disableWorldIsolation', false)) {
      const domWindow = this.domWindow();
      const world = this._runtime.createExecutionContext(domWindow, domWindow, {
        frameId: this.id(),
        name,
      });
      this._worldNameToContext.set(name, world);
      return world;
    }
    let sandbox;
    if (useMaster && ChromeUtils.camouGetBool('forceScopeAccess', false)) {
      sandbox = this._getMasterSandbox();
    } else {
      // An expanded principal cannot hold the system principal, which
      // about:config and the other privileged pages run with. Their world
      // needs its own compartment too, for the debugger to attach to it.
      const documentPrincipal = this.domWindow().document.nodePrincipal;
      const isSystem = documentPrincipal.isSystemPrincipal;
      const principal = isSystem ? documentPrincipal : [this.domWindow()]; // extended principal
      sandbox = Cu.Sandbox(principal, {
        sandboxPrototype: this.domWindow(),
        wantComponents: false,
        wantExportHelpers: false,
        wantXrays: true,
        freshCompartment: isSystem,
      });
    }
    // Camoucat: make the world's self-references mean the world's own global.
    //
    // Without this they resolve through sandboxPrototype to the page's window,
    // so `window.x = 1` and `globalThis.x = 1` land in different places and only
    // the latter is readable back. Playwright calls its bindings as
    // `globalThis[name]` and survives, but anything using `window[name]` --
    // expose_function() as it is documented, and any page script the automation
    // evaluates -- silently reads undefined (#628 follow-up).
    //
    // `self` has to move with `window`, not be left behind: `window === self`
    // holds in every real global, and fixing only `window` swaps one asymmetry
    // for another. It is the alias UMD and webpack bundles reach for, so an
    // add_init_script() payload that is a bundle writes to one and reads the
    // other. `frames` is the same identity (`window.frames === window`
    // everywhere); indexed child access still works, since a numeric key misses
    // on the sandbox and resolves on the page window through the prototype.
    //
    // `top` and `parent` are only aliases in a top-level frame. In a subframe
    // they name genuinely different windows, and the page's own values are the
    // right answer, so leave them alone there.
    //
    // Nothing is lost: the sandbox still inherits every real window property
    // through its prototype, so window.document, window.location and friends
    // resolve exactly as before.
    const domWindow = this.domWindow();
    const selfNames = ['window', 'self', 'frames'];
    if (!this._browsingContext.parent)
      selfNames.push('top', 'parent');
    for (const selfName of selfNames) {
      Object.defineProperty(sandbox, selfName, {
        value: sandbox,
        configurable: true,
        writable: true,
        enumerable: false,
      });
    }
    const world = this._runtime.createExecutionContext(this.domWindow(), sandbox, {
      frameId: this.id(),
      name,
    });
    // Camoucat: give the default world a main-world twin for the `mw:` escape
    // hatch (Runtime.js). Only the default world gets one -- that is where
    // page.evaluate() lands; Playwright's own utility world has no business
    // reaching into the page.
    if (!name && ChromeUtils.camouGetBool('allowMainWorld', false))
      world.enableMainWorld(() => this.domWindow());
    this._worldNameToContext.set(name, world);
    return world;
  }

  unsafeObject(objectId) {
    for (const context of this._worldNameToContext.values()) {
      const result = context.unsafeObject(objectId);
      if (result)
        return result.object;
    }
    throw new Error('Cannot find object with id = ' + objectId);
  }

  dispose() {
    for (const context of this._worldNameToContext.values())
      this._runtime.destroyExecutionContext(context);
    this._worldNameToContext.clear();

    // Camoucat: release the master sandbox with the frame.
    //
    // This method came from upstream, which has no such field, so when
    // _masterSandbox was added only the navigation path (_onGlobalObjectCleared)
    // learned to drop it. A frame that is *destroyed* rather than navigated --
    // an iframe removed from the DOM, which is what an ad stack does
    // continuously -- kept it.
    //
    // It matters more than an ordinary stale reference: the sandbox is built
    // over `sandboxPrototype: domWindow` with a system principal, so while it
    // is alive it holds the window's global, and with it the whole document.
    // Nuking severs the cross-compartment wrappers so the compartment can
    // actually go away; dropping the reference alone leaves that to the cycle
    // collector's goodwill.
    if (this._masterSandbox) {
      try {
        Cu.nukeSandbox(this._masterSandbox);
      } catch (e) {
        // Already nuked, or the compartment is gone. Either way the reference
        // below is what matters, and a throw here would abort frame teardown.
      }
      this._masterSandbox = null;
    }
  }

  _addBinding(worldName, name, script) {
    if (!this.domWindow())
      return;
    let executionContext = this._worldNameToContext.get(worldName);
    if (worldName && !executionContext)
      executionContext = this._createIsolatedContext(worldName);
    if (executionContext)
      executionContext.addBinding(name, script);
  }

  _onGlobalObjectCleared() {
    const webSocketService = this._frameTree._webSocketEventService;
    if (this._webSocketListenerInnerWindowId && webSocketService.hasListenerFor(this._webSocketListenerInnerWindowId))
      webSocketService.removeListener(this._webSocketListenerInnerWindowId, this._webSocketListener);
    this._webSocketListenerInnerWindowId = this.domWindow().windowGlobalChild.innerWindowId;
    webSocketService.addListener(this._webSocketListenerInnerWindowId, this._webSocketListener);

    for (const context of this._worldNameToContext.values())
      this._runtime.destroyExecutionContext(context);
    this._worldNameToContext.clear();

    // Camoucat: scope the default execution context to a sandbox so that
    // page.evaluate() -- which Playwright routes to the world named '' -- runs
    // in its own compartment instead of the page's. Nothing the automation
    // evaluates is then reachable by page script, and page-installed traps
    // (poisoned prototypes, hooked Function.prototype.toString, window getters)
    // do not see it. Upstream Playwright puts this context on the page window
    // itself; that is the leak this fork exists to avoid.
    //
    // The cost, and the reason Runtime.js keeps a `mw:` escape hatch: with Xray
    // vision the page's own JS state is invisible from here, so
    // page.evaluate('window.pageVar') reads undefined.
    //
    // Drop the master sandbox with the document it was created for. It is the
    // only world that would otherwise outlive a navigation, and a persistent
    // global means state written by evaluate() on one page is still there on
    // the next -- every other world starts empty per document.
    this._masterSandbox = null;
    // Camoucat: open the window.setXxx() fingerprint setters for the init
    // scripts below. A window is created sealed, so this is the only moment
    // they exist -- see nsGlobalWindowInner::CamouSettersSealed.
    const camouInnerWindowId = this.domWindow().windowGlobalChild.innerWindowId;
    ChromeUtils.camouUnsealFingerprintSetters(camouInnerWindowId);

    this._createIsolatedContext('', true);
    for (const [name, world] of this._frameTree._isolatedWorlds) {
      if (name)
        this._createIsolatedContext(name);
      const executionContext = this._worldNameToContext.get(name);
      // Add bindings before evaluating scripts.
      for (const [name, script] of world._bindings)
        executionContext.addBinding(name, script);
      for (const script of world._scriptsToEvaluateOnNewDocument)
        this._evaluateInitScript(executionContext, script);
    }

    // Close them again. The init scripts have had their turn and page script
    // has not run yet, so this is the last moment at which nobody untrusted has
    // been able to look.
    //
    // Trusting each setter to remove itself when called only ever covered the
    // setters a given fingerprint happened to set. A value the config left
    // alone (no timezone, no IPv6) left its setter sitting on window, and a
    // launch that registers no init script at all -- Camoucat() +
    // browser.new_page(), the documented default -- left all of them. Window
    // properties no other Firefox has are a sharper fingerprint than anything
    // they were hiding.
    ChromeUtils.camouSealFingerprintSetters(camouInnerWindowId);

    const url = this.docShell().QueryInterface(Ci.nsIWebNavigation).currentURI?.spec;
    // With a navigation to about:blank pending, its own commit follows.
    if (url === 'about:blank' && !this._url && !this._pendingNavigationId) {
      // Sometimes FrameTree is created too early, before the location has been set.
      this._url = url;
      this._frameTree.emit(FrameTree.Events.NavigationCommitted, this);
    }

    this._updateJavaScriptDisabled();
  }

  // Camoucat: the init-script half of _onGlobalObjectCleared(), for a document
  // that already has its execution contexts. The setters open and close
  // around it in this one turn, so no page script sees them.
  _runInitScriptsOnCurrentDocument() {
    const camouInnerWindowId = this.domWindow().windowGlobalChild.innerWindowId;
    ChromeUtils.camouUnsealFingerprintSetters(camouInnerWindowId);
    try {
      for (const [name, world] of this._frameTree._isolatedWorlds) {
        const executionContext = this._worldNameToContext.get(name);
        if (!executionContext)
          continue;
        for (const script of world._scriptsToEvaluateOnNewDocument)
          this._evaluateInitScript(executionContext, script);
      }
    } finally {
      ChromeUtils.camouSealFingerprintSetters(camouInnerWindowId);
    }
  }

  // Camoucat: run an init script in the world it asked for.
  //
  // Init scripts land in the default world, which is a sandbox the page cannot
  // see -- so a script meant to patch what a *site* observes silently patched
  // nothing, while page.evaluate() read it back happily from the sandbox and
  // every automation-side check kept reporting success (#738). The `mw:` prefix
  // is the same opt-in page.evaluate() already has (Runtime.js).
  //
  // Refusals here are loud on purpose. evaluateScriptSafely() routes everything
  // into dump(), so a dropped script is invisible; for a spoofing tool, silently
  // not spoofing is the worst failure available.
  _evaluateInitScript(executionContext, script) {
    const mainWorldSource = mainWorldInitScript(script);
    if (mainWorldSource === null) {
      executionContext.evaluateScriptSafely(script);
      return;
    }
    if (!ChromeUtils.camouGetBool('allowMainWorld', false)) {
      dump('JUGGLER: init script requested the main world with "mw:", but main ' +
           'world access is off. Launch with main_world_eval=True. Script NOT run.\n');
      return;
    }
    const mainWorldContext = executionContext.mainWorldContext();
    if (!mainWorldContext) {
      dump('JUGGLER: init script requested the main world, but this world has no ' +
           'main-world twin. Script NOT run.\n');
      return;
    }
    mainWorldContext.evaluateScriptSafely(mainWorldSource);
  }

  _updateJavaScriptDisabled() {
    if (this._browsingContext.currentWindowContext)
      this._browsingContext.currentWindowContext.allowJavascript = !this._frameTree._javaScriptDisabled;
  }

  mainExecutionContext() {
    return this._worldNameToContext.get('');
  }

  textInputProcessor() {
    if (!this._textInputProcessor) {
      this._textInputProcessor = Cc["@mozilla.org/text-input-processor;1"].createInstance(Ci.nsITextInputProcessor);
    }
    this._textInputProcessor.beginInputTransactionForTests(this.docShell().DOMWindow);
    return this._textInputProcessor;
  }

  pendingNavigationId() {
    return this._pendingNavigationId;
  }

  // The document is back as it was left: to the driver, a navigation of its own.
  restoredFromBFCache() {
    this._pendingNavigationId = null;
    this._restoredFromNavigationId = this._lastCommittedNavigationId;
    this._lastCommittedNavigationId = `nav-restored-${helper.generateId()}`;
  }

  // The navigation the bfcache brought back, while that is the last one.
  restoredFromNavigationId() {
    return this._restoredFromNavigationId;
  }

  lastCommittedNavigationId() {
    return this._lastCommittedNavigationId;
  }

  docShell() {
    return this._browsingContext.docShell;
  }

  domWindow() {
    return this.docShell()?.domWindow;
  }

  name() {
    // Null for a frame whose element is in another process (PageHandler keeps
    // its name); a page's own element is in the browser's.
    const frameElement = this._browsingContext.parent && this._browsingContext.embedderElement;
    let name = '';
    if (frameElement)
      name = frameElement.getAttribute('name') || frameElement.getAttribute('id') || '';
    return name;
  }

  parentFrame() {
    return this._parentFrame;
  }

  id() {
    return this._frameId;
  }

  url() {
    return this._url;
  }

}

class Worker {
  constructor(frame, workerDebugger) {
    this._frame = frame;
    this._workerId = helper.generateId();
    this._workerDebugger = workerDebugger;

    workerDebugger.initialize('resource://gre/modules/juggler/content/WorkerMain.js');

    this._channel = new SimpleChannel(`content::worker[${this._workerId}]`, 'worker-' + this._workerId);
    this._channel.setTransport({
      sendMessage: obj => workerDebugger.postMessage(JSON.stringify(obj)),
      dispose: () => {},
    });
    this._workerDebuggerListener = {
      QueryInterface: ChromeUtils.generateQI([Ci.nsIWorkerDebuggerListener]),
      onMessage: msg => void this._channel._onMessage(JSON.parse(msg)),
      onClose: () => void this._channel.dispose(),
      onError: (filename, lineno, message) => {
        dump(`WARNING: Error in worker: ${message} @${filename}:${lineno}\n`);
      },
    };
    workerDebugger.addListener(this._workerDebuggerListener);
  }

  channel() {
    return this._channel;
  }

  frame() {
    return this._frame;
  }

  id() {
    return this._workerId;
  }

  url() {
    return this._workerDebugger.url;
  }

  dispose() {
    this._channel.dispose();
    this._workerDebugger.removeListener(this._workerDebuggerListener);
  }
}

function channelId(channel) {
  if (channel instanceof Ci.nsIIdentChannel) {
    const identChannel = channel.QueryInterface(Ci.nsIIdentChannel);
    return String(identChannel.channelId);
  }
  return helper.generateId();
}



