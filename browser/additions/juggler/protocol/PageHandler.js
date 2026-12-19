/* This Source Code Form is subject to the terms of the Mozilla Public
 * License, v. 2.0. If a copy of the MPL was not distributed with this
 * file, You can obtain one at http://mozilla.org/MPL/2.0/. */

"use strict";

const {Helper, EventWatcher} = ChromeUtils.importESModule('resource://gre/modules/juggler/Helper.js');
const {NetUtil} = ChromeUtils.importESModule('resource://gre/modules/NetUtil.sys.mjs');
const {NetworkObserver, PageNetwork} = ChromeUtils.importESModule('resource://gre/modules/juggler/NetworkObserver.js');
const {PageTarget} = ChromeUtils.importESModule('resource://gre/modules/juggler/TargetRegistry.js');
const {setTimeout} = ChromeUtils.importESModule('resource://gre/modules/Timer.sys.mjs');
const {MouseDispatch, kAckDeadlineMs} = ChromeUtils.importESModule('resource://gre/modules/juggler/input/MouseDispatch.js');
const kMoveIntervalMs = 8; // a 125 Hz mouse

// Camoucat: one Page.dispatchWheelEvent is one wheel event (see
// Page.dispatchWheelEvent below and docs/input-dispatch.md). Pacing a scroll
// into notches over time is the driver's job, not the browser's.
const kPxPerNotch = 100;
const kLinesPerNotch = 3;
const kPxPerMacLine = 16;

// Camoucat: how the claimed OS counts a press in place and repeats a held key
// (docs/input-dispatch.md, "Click count" and "Key repeat").
const kOsInput = {
  windows: {clickMs: 500, repeatDelayMs: 500, repeatEveryMs: 31.25, modifiersRepeat: true},
  macos: {clickMs: 500, repeatDelayMs: 500, repeatEveryMs: 1000 / 12, modifiersRepeat: false},
  linux: {clickMs: 400, repeatDelayMs: 500, repeatEveryMs: 30, modifiersRepeat: false},
};
const kModifierKeys = new Set(['Shift', 'Control', 'Alt', 'Meta', 'AltGraph', 'CapsLock']);

const Cc = Components.classes;
const Ci = Components.interfaces;
const Cu = Components.utils;
const XUL_NS = 'http://www.mozilla.org/keymaster/gatekeeper/there.is.only.xul';
const helper = new Helper();

function boundingRect(quads) {
  const points = quads.flatMap(({p1, p2, p3, p4}) => [p1, p2, p3, p4]);
  if (!points.length)
    return undefined;
  const xs = points.map(({x}) => x), ys = points.map(({y}) => y);
  const x = Math.min(...xs), y = Math.min(...ys);
  return {x, y, width: Math.max(...xs) - x, height: Math.max(...ys) - y};
}

function hashConsoleMessage(params) {
  return params.location.lineNumber + ':' + params.location.columnNumber + ':' + params.location.url;
}

// Camoufox: Playwright implements route_web_socket() by replacing
// window.WebSocket from an init script and exposing a '__pwWebSocketBinding'
// in the default world (#775). Under world isolation that world is a sandbox
// the page cannot see, so the mock lands where page script never looks and
// sockets opened by the page are silently never intercepted. Reject the
// installation instead: a loud protocol error beats an API that reports
// success and drops every frame. Intercepting below the DOM object remains
// future work; this is only the interim failure. The markers are specific to
// WebSocket routing -- other Playwright-internal bindings (__pwWebAuthnBinding,
// __pw_fn_* evaluate callbacks, the recorder's) keep working under isolation.
const kWebSocketRouteBinding = '__pwWebSocketBinding';

function rejectWebSocketRoute() {
  if (ChromeUtils.camouGetBool('disableWorldIsolation', false))
    return;
  throw new Error("route_web_socket() is not supported under world isolation: " +
    "Playwright installs its WebSocket mock and '__pwWebSocketBinding' in the isolated world, " +
    'so WebSockets opened by page script would never be intercepted and routing would silently ' +
    "do nothing (#775). Disable world isolation (launch config 'disableWorldIsolation': true) " +
    'to use route_web_socket(), or remove the route.');
}

// Direct addBinding calls (older clients, raw Juggler clients) carry the
// binding name as a parameter.
export function rejectWebSocketRouteBinding(name) {
  if (name === kWebSocketRouteBinding)
    rejectWebSocketRoute();
}

// Current clients register each binding from an init script body and install
// the WebSocket mock through another, both via setInitScripts rather than as a
// binding name. Playwright 1.62.0 (camoucore 0.8.1) generates these exact
// fragments: the bindings controller's addBinding template produces
//   globalThis['__playwright__binding__controller__'].addBinding("__pwWebSocketBinding", false)
// and packages/injected/src/webSocketMock.ts produces
//   globalThis.__pwWebSocketDispatch = (request) => {
// Match the fragments, not the bare names: an ordinary init script mentioning
// a name in a string or comment must keep working under isolation.
const kWebSocketRouteBindingInit = 'addBinding("__pwWebSocketBinding"';
const kWebSocketRouteDispatchInit = 'globalThis.__pwWebSocketDispatch';

export function rejectWebSocketRouteInitScripts(scripts) {
  if ((scripts || []).some(({script}) => script &&
      (script.includes(kWebSocketRouteBindingInit) ||
       script.includes(kWebSocketRouteDispatchInit))))
    rejectWebSocketRoute();
}

class WorkerHandler {
  constructor(session, contentChannel, workerId) {
    this._session = session;
    this._contentWorker = contentChannel.connect(workerId);
    this._workerConsoleMessages = new Set();
    this._workerId = workerId;

    const emitWrappedProtocolEvent = eventName => {
      return params => {
        this._session.emitEvent('Page.dispatchMessageFromWorker', {
          workerId,
          message: JSON.stringify({method: eventName, params}),
        });
      }
    }

    this._eventListeners = [
      contentChannel.register(workerId, {
        runtimeConsole: (params) => {
          this._workerConsoleMessages.add(hashConsoleMessage(params));
          emitWrappedProtocolEvent('Runtime.console')(params);
        },
        runtimeExecutionContextCreated: emitWrappedProtocolEvent('Runtime.executionContextCreated'),
        runtimeExecutionContextDestroyed: emitWrappedProtocolEvent('Runtime.executionContextDestroyed'),
      }),
    ];
  }

  async sendMessage(message) {
    const [domain, method] = message.method.split('.');
    if (domain !== 'Runtime')
      throw new Error('ERROR: can only dispatch to Runtime domain inside worker');
    const result = await this._contentWorker.send(method, message.params);
    this._session.emitEvent('Page.dispatchMessageFromWorker', {
      workerId: this._workerId,
      message: JSON.stringify({result, id: message.id}),
    });
  }

  dispose() {
    this._contentWorker.dispose();
    helper.removeListeners(this._eventListeners);
  }
}

export class PageHandler {
  constructor(target, session, contentChannel) {
    this._session = session;
    this._contentChannel = contentChannel;
    this._workers = new Map();
    // The page's processes (_addHost), which has each execution context, and
    // the frames reported: their parent, name and the host that reported them.
    this._hosts = new Map();
    this._contextToHost = new Map();
    this._frames = new Map();

    this._pageTarget = target;
    this._pageNetwork = PageNetwork.forPageTarget(target);

    this._isDragging = false;
    this._dragWatcher = null;
    // GTK: how many moves the current drag session has had, and whether it has
    // taken the pointer from the window yet (_dragMotion).
    this._dragMoves = 0;
    this._dragHasPointer = false;
    // The process the drag started in, which holds its session.
    this._dragHost = null;
    // The process the fingers are in, and its viewport's offset.
    this._touch = null;
    this._lastMousePosition = { x: 0, y: 0 };
    // Camoucat: the last point a mousemove asked for, and where it put the
    // pointer (at), so a move that would not move it is skipped (it would
    // never be acked).
    this._lastTrackedPos = { x: 0, y: 0, at: { x: 0, y: 0 } };
    // Camoucat: the OS's click count and the presses it is counted from, in
    // device pixels (_countPress), and the key the OS is repeating (_holdKey).
    this._clicks = { count: 0, button: -1, downAt: -Infinity, down: null, up: null, single: null };
    this._heldKey = null;
    // Camoucat: documents whose content process accepts user input (see
    // _awaitUserInputGate), keyed by WindowGlobalParent.
    this._userInputGateOpen = new WeakSet();

    this._networkEventsForUnreportedFrameIds = new Map();

    // `Page.ready` protocol event is emitted whenever page has completed initialization, e.g.
    // finished all the transient navigations to the `about:blank`.
    //
    // We'd like to avoid reporting meaningful events before the `Page.ready` since they are likely
    // to be ignored by the protocol clients.
    this._isPageReady = false;

    if (this._pageTarget.videoRecordingInfo())
      this._onVideoRecordingStarted();

    this._pageEventSink = {};
    helper.decorateAsEventEmitter(this._pageEventSink);

    this._pendingEventWatchers = new Set();
    this._moveDelivery = null;
    // Arrival order of mouse commands (beforeDispatch).
    this._mouseTurn = Promise.resolve();
    this._mouseTurns = new Map();
    this._lastMoveAt = 0;
    this._eventListeners = [
      helper.on(this._pageTarget, PageTarget.Events.DialogOpened, this._onDialogOpened.bind(this)),
      helper.on(this._pageTarget, PageTarget.Events.DialogClosed, this._onDialogClosed.bind(this)),
      helper.on(this._pageTarget, PageTarget.Events.Crashed, () => {
        this._session.emitEvent('Page.crashed', {});
      }),
      helper.on(this._pageTarget, PageTarget.Events.ScreencastStarted, this._onVideoRecordingStarted.bind(this)),
      helper.on(this._pageTarget, PageTarget.Events.ScreencastFrame, this._onScreencastFrame.bind(this)),
      helper.on(this._pageNetwork, PageNetwork.Events.Request, this._handleNetworkEvent.bind(this, 'Network.requestWillBeSent')),
      helper.on(this._pageNetwork, PageNetwork.Events.Response, this._handleNetworkEvent.bind(this, 'Network.responseReceived')),
      helper.on(this._pageNetwork, PageNetwork.Events.RequestFinished, this._handleNetworkEvent.bind(this, 'Network.requestFinished')),
      helper.on(this._pageNetwork, PageNetwork.Events.RequestFailed, this._handleNetworkEvent.bind(this, 'Network.requestFailed')),
      helper.on(this._pageTarget, PageTarget.Events.FrameHostCreated, this._addHost.bind(this)),
      helper.on(this._pageTarget, PageTarget.Events.FrameHostDestroyed, this._removeHost.bind(this)),
    ];
    this._pageHost = this._addHost(null);
    for (const frameHost of this._pageTarget.frameHosts())
      this._addHost(frameHost);
  }

  // One process's part of the page: the page's own, or a cross-site iframe's
  // (`frameHost`). Each has its own channel; the driver sees one page.
  _addHost(frameHost) {
    const channel = frameHost ? frameHost.channel() : this._contentChannel;
    const host = {
      frameHost,
      channel,
      page: channel.connect('page'),
      // An iframe's process starts on a blank document nobody navigated to.
      committed: !frameHost,
      listeners: [],
    };
    const emitProtocolEvent = eventName => {
      return (...args) => this._session.emitEvent(eventName, ...args);
    }
    // Events of a frame, from the process its document is in.
    const emitFrameEvent = eventName => {
      return params => {
        if (host.committed && this._hostForFrame(params.frameId) === host)
          this._session.emitEvent(eventName, params);
      };
    };
    host.listeners = [
      channel.register('page', {
        pageBindingCalled: emitProtocolEvent('Page.bindingCalled'),
        pageDispatchMessageFromWorker: emitProtocolEvent('Page.dispatchMessageFromWorker'),
        pageEventFired: emitFrameEvent('Page.eventFired'),
        pageFileChooserOpened: emitProtocolEvent('Page.fileChooserOpened'),
        pageFrameAttached: this._onFrameAttached.bind(this, host),
        pageFrameDetached: this._onFrameDetached.bind(this),
        pageLinkClicked: emitProtocolEvent('Page.linkClicked'),
        pageWillOpenNewWindowAsynchronously: emitProtocolEvent('Page.willOpenNewWindowAsynchronously'),
        pageNavigationAborted: this._onNavigationAborted.bind(this, host),
        pageNavigationCommitted: this._onNavigationCommitted.bind(this, host),
        pageNavigationStarted: this._onNavigationStarted.bind(this),
        pageReady: () => frameHost || this._onPageReady(),
        pageInputEvent: event => {
          if (event.type === 'dragstart')
            this._dragHost = host;
          this._pageEventSink.emit(event.type, event);
        },
        pageSameDocumentNavigation: emitFrameEvent('Page.sameDocumentNavigation'),
        pageUncaughtError: emitProtocolEvent('Page.uncaughtError'),
        pageWorkerCreated: this._onWorkerCreated.bind(this, host),
        pageWorkerDestroyed: this._onWorkerDestroyed.bind(this),
        runtimeConsole: params => {
          const consoleMessageHash = hashConsoleMessage(params);
          for (const worker of this._workers.values()) {
            if (worker._workerConsoleMessages.has(consoleMessageHash)) {
              worker._workerConsoleMessages.delete(consoleMessageHash);
              return;
            }
          }
          this._session.emitEvent('Runtime.console', params);
        },
        runtimeExecutionContextCreated: this._onExecutionContextCreated.bind(this, host),
        runtimeExecutionContextDestroyed: this._onExecutionContextDestroyed.bind(this),
        runtimeExecutionContextsCleared: () => this._clearHost(host),

        webSocketCreated: emitProtocolEvent('Page.webSocketCreated'),
        webSocketOpened: emitProtocolEvent('Page.webSocketOpened'),
        webSocketClosed: emitProtocolEvent('Page.webSocketClosed'),
        webSocketFrameReceived: emitProtocolEvent('Page.webSocketFrameReceived'),
        webSocketFrameSent: emitProtocolEvent('Page.webSocketFrameSent'),
      }),
    ];
    if (frameHost) {
      this._hosts.set(frameHost, host);
      if (this._frames.has(frameHost.frameId()))
        frameHost.setReported();
    }
    return host;
  }

  // What a process left behind when it went, or is about to report anew.
  _clearHost(host) {
    for (const [workerId, worker] of [...this._workers]) {
      if (worker.host === host)
        this._onWorkerDestroyed({workerId});
    }
    for (const [executionContextId, owner] of [...this._contextToHost]) {
      if (owner === host)
        this._onExecutionContextDestroyed({executionContextId});
    }
  }

  _removeHost(frameHost) {
    const host = this._hosts.get(frameHost);
    if (!host)
      return;
    this._clearHost(host);
    this._hosts.delete(frameHost);
    host.page.dispose();
    helper.removeListeners(host.listeners);
  }

  // The process the frame's document is in.
  _hostForFrame(frameId) {
    const frameHost = this._pageTarget.frameHost(frameId);
    return (frameHost && this._hosts.get(frameHost)) ?? this._frames.get(frameId)?.reporter ?? this._pageHost;
  }

  _hostForContext(executionContextId) {
    const host = this._contextToHost.get(executionContextId);
    if (!host)
      throw new Error('Failed to find execution context with id = ' + executionContextId);
    return host;
  }

  // The process that embeds a host's frame.
  _embedderHost(host) {
    return this._frames.get(host.frameHost.frameId())?.reporter ?? this._pageHost;
  }

  _innerHost(frameId) {
    const frameHost = this._pageTarget.frameHost(frameId);
    return frameHost?.isReported() ? this._hosts.get(frameHost) : undefined;
  }

  // The process whose document is at a point of the page's viewport, and the
  // point in that process's own root viewport.
  async _hostAtPoint(x, y) {
    let host = this._pageHost;
    // Most pages have no other process to ask about.
    while (this._hosts.size) {
      const inner = await host.page.send('remoteFrameAtPoint', {x, y});
      const innerHost = inner && this._innerHost(inner.frameId);
      if (!innerHost)
        break;
      host = innerHost;
      ({x, y} = inner);
    }
    return {host, x, y};
  }

  async _focusedHost() {
    let host = this._pageHost;
    while (this._hosts.size) {
      const frameId = await host.page.send('focusedRemoteFrame');
      const innerHost = frameId && this._innerHost(frameId);
      if (!innerHost)
        break;
      host = innerHost;
    }
    return host;
  }

  async dispose() {
    this._heldKey = null;
    for (const host of [this._pageHost, ...this._hosts.values()]) {
      host.page.dispose();
      helper.removeListeners(host.listeners);
    }
    for (const watcher of this._pendingEventWatchers)
      watcher.dispose();
    helper.removeListeners(this._eventListeners);
  }

  _onVideoRecordingStarted() {
    const info = this._pageTarget.videoRecordingInfo();
    this._session.emitEvent('Page.videoRecordingStarted', { screencastId: info.sessionId, file: info.file });
  }

  _onScreencastFrame(params) {
    this._session.emitEvent('Page.screencastFrame', params);
  }

  _onPageReady(event) {
    this._isPageReady = true;
    this._session.emitEvent('Page.ready');
    for (const dialog of this._pageTarget.dialogs())
      this._onDialogOpened(dialog);
  }

  _onDialogOpened(dialog) {
    if (!this._isPageReady)
      return;
    this._session.emitEvent('Page.dialogOpened', {
      dialogId: dialog.id(),
      type: dialog.type(),
      message: dialog.message(),
      defaultValue: dialog.defaultValue(),
    });
  }

  _onDialogClosed(dialog) {
    if (!this._isPageReady)
      return;
    this._session.emitEvent('Page.dialogClosed', { dialogId: dialog.id(), });
  }

  _onWorkerCreated(host, {workerId, frameId, url}) {
    const worker = new WorkerHandler(this._session, host.channel, workerId);
    worker.host = host;
    this._workers.set(workerId, worker);
    this._session.emitEvent('Page.workerCreated', {workerId, frameId, url});
  }

  _onWorkerDestroyed({workerId}) {
    const worker = this._workers.get(workerId);
    if (!worker)
      return;
    this._workers.delete(workerId);
    worker.dispose();
    this._session.emitEvent('Page.workerDestroyed', {workerId});
  }

  _handleNetworkEvent(protocolEventName, eventDetails, frameId) {
    if (!this._frames.has(frameId)) {
      let events = this._networkEventsForUnreportedFrameIds.get(frameId);
      if (!events) {
        events = [];
        this._networkEventsForUnreportedFrameIds.set(frameId, events);
      }
      events.push({eventName: protocolEventName, eventDetails});
    } else {
      this._session.emitEvent(protocolEventName, eventDetails);
    }
  }

  _onFrameAttached(host, {frameId, parentFrameId, name}) {
    // An iframe's process starts from the iframe, which its parent's reported.
    if (host.frameHost?.frameId() === frameId)
      return;
    this._frames.set(frameId, {parentFrameId, name, reporter: host});
    this._session.emitEvent('Page.frameAttached', {frameId, parentFrameId});
    const events = this._networkEventsForUnreportedFrameIds.get(frameId) || [];
    this._networkEventsForUnreportedFrameIds.delete(frameId);
    for (const {eventName, eventDetails} of events)
      this._session.emitEvent(eventName, eventDetails);
    this._pageTarget.frameHost(frameId)?.setReported();
  }

  _onFrameDetached({frameId}) {
    if (!this._frames.has(frameId))
      return;
    this._forgetFramesIn(frameId);
    this._forgetFrame(frameId);
    this._session.emitEvent('Page.frameDetached', {frameId});
  }

  _forgetFrame(frameId) {
    this._frames.delete(frameId);
    if (this._pageTarget.frameHost(frameId)?.isReported())
      this._pageTarget.removeFrameHost(frameId);
  }

  // The driver drops a frame's children with its document.
  _forgetFramesIn(frameId) {
    for (const [childId, {parentFrameId}] of [...this._frames]) {
      if (parentFrameId === frameId) {
        this._forgetFramesIn(childId);
        this._forgetFrame(childId);
      }
    }
  }

  _onNavigationStarted({frameId, navigationId, name}) {
    const frame = this._frames.get(frameId);
    // An iframe's own process does not see the element its name is on.
    if (frame && name)
      frame.name = name;
    this._session.emitEvent('Page.navigationStarted', {frameId, navigationId});
  }

  _onNavigationAborted(host, params) {
    if (this._hostForFrame(params.frameId) !== host)
      return;
    host.committed = true;
    this._session.emitEvent('Page.navigationAborted', params);
  }

  _onNavigationCommitted(host, params) {
    // A frame that moves back into the process around it has no channel there
    // to announce itself: this is the first the browser side hears of it.
    const frameHost = this._pageTarget.frameHost(params.frameId);
    if (frameHost && !frameHost.isCurrent() && this._frames.get(params.frameId)?.reporter === host)
      this._pageTarget.removeFrameHost(params.frameId);
    if (this._hostForFrame(params.frameId) !== host)
      return;
    if (host.frameHost?.frameId() === params.frameId) {
      if (!params.navigationId)
        return;
      host.committed = true;
      params.name = this._frames.get(params.frameId)?.name ?? '';
    }
    this._forgetFramesIn(params.frameId);
    const { restoredFrom, ...committed } = params;
    if (restoredFrom)
      this._pageNetwork.replayDocument(restoredFrom, params.navigationId);
    this._session.emitEvent('Page.navigationCommitted', committed);
  }

  _onExecutionContextCreated(host, params) {
    this._contextToHost.set(params.executionContextId, host);
    this._session.emitEvent('Runtime.executionContextCreated', params);
  }

  _onExecutionContextDestroyed(params) {
    if (this._contextToHost.delete(params.executionContextId))
      this._session.emitEvent('Runtime.executionContextDestroyed', params);
  }

  async ['Page.close']({runBeforeUnload}) {
    // Postpone target close to deliver response in session.
    Services.tm.dispatchToMainThread(() => {
      this._pageTarget.close(runBeforeUnload);
    });
  }

  async ['Page.setViewportSize']({viewportSize}) {
    await this._pageTarget.setViewportSize(viewportSize === null ? undefined : viewportSize);
  }

  async ['Page.setZoom']({zoom}) {
    await this._pageTarget.setZoom(zoom);
  }

  async ['Runtime.evaluate'](options) {
    return await this._hostForContext(options.executionContextId).page.send('evaluate', options);
  }

  async ['Runtime.callFunction'](options) {
    return await this._hostForContext(options.executionContextId).page.send('callFunction', options);
  }

  async ['Runtime.getObjectProperties'](options) {
    return await this._hostForContext(options.executionContextId).page.send('getObjectProperties', options);
  }

  async ['Runtime.disposeObject'](options) {
    return await this._hostForContext(options.executionContextId).page.send('disposeObject', options);
  }

  async ['Heap.collectGarbage']() {
    Services.obs.notifyObservers(null, "child-gc-request");
    Cu.forceGC();
    Services.obs.notifyObservers(null, "child-cc-request");
    Cu.forceCC();
  }

  async ['Network.getResponseBody']({requestId}) {
    return this._pageNetwork.getResponseBody(requestId);
  }

  async ['Network.setExtraHTTPHeaders']({headers}) {
    this._pageNetwork.setExtraHTTPHeaders(headers);
  }

  async ['Network.setRequestInterception']({enabled, bypassServiceWorker}) {
    if (enabled)
      this._pageNetwork.enableRequestInterception(bypassServiceWorker);
    else
      this._pageNetwork.disableRequestInterception();
  }

  async ['Network.resumeInterceptedRequest']({requestId, url, method, headers, postData}) {
    this._pageNetwork.resumeInterceptedRequest(requestId, url, method, headers, postData);
  }

  async ['Network.abortInterceptedRequest']({requestId, errorCode}) {
    this._pageNetwork.abortInterceptedRequest(requestId, errorCode);
  }

  async ['Network.fulfillInterceptedRequest']({requestId, status, statusText, headers, base64body}) {
    this._pageNetwork.fulfillInterceptedRequest(requestId, status, statusText, headers, base64body);
  }

  async ['Accessibility.getFullAXTree'](params) {
    return await this._pageHost.page.send('getFullAXTree', params);
  }

  async ['Page.setFileInputFiles'](options) {
    return await this._hostForFrame(options.frameId).page.send('setFileInputFiles', options);
  }

  async ['Page.setEmulatedMedia']({colorScheme, type, reducedMotion, forcedColors, contrast}) {
    this._pageTarget.setColorScheme(colorScheme || null);
    this._pageTarget.setReducedMotion(reducedMotion || null);
    this._pageTarget.setForcedColors(forcedColors || null);
    this._pageTarget.setContrast(contrast || null);
    this._pageTarget.setEmulatedMedia(type);
  }

  async ['Page.bringToFront'](options) {
    // Camoucat: and the page takes the focus, as when a user clicks into it.
    // Raising the window alone left focus on nothing once another window had
    // been open, and the page never learnt it was the active tab again.
    // Waits (bounded) for the window manager to activate the window, so the
    // page reads as focused once the call returns, as it does for a user.
    await this._pageTarget.activateAndRun(() => this._focusFrontPage());
  }

  async ['Page.setCacheDisabled']({cacheDisabled}) {
    return await this._pageTarget.setCacheDisabled(cacheDisabled);
  }

  async ['Page.addBinding']({ worldName, name, script }) {
    rejectWebSocketRouteBinding(name);
    return await this._pageTarget.addBinding(worldName, name, script);
  }

  async ['Page.adoptNode'](options) {
    const host = this._hostForContext(options.executionContextId);
    // No page can reach a node across processes.
    if (options.objectId && this._hostForFrame(options.frameId) !== host)
      return { remoteObject: null };
    return await host.page.send('adoptNode', options);
  }

  async ['Page.screenshot']({ mimeType, clip, omitDeviceScaleFactor, quality }) {
    const rect = new DOMRect(clip.x, clip.y, clip.width, clip.height);

    const browsingContext = this._pageTarget.linkedBrowser().browsingContext;
    // `win.devicePixelRatio` returns a non-overriden value to priveleged code.
    // See https://bugzilla.mozilla.org/show_bug.cgi?id=1761032
    // See https://phabricator.services.mozilla.com/D141323
    const devicePixelRatio = browsingContext.overrideDPPX || this._pageTarget._window.devicePixelRatio;
    const scale = omitDeviceScaleFactor ? 1 : devicePixelRatio;
    const canvasWidth = rect.width * scale;
    const canvasHeight = rect.height * scale;

    const MAX_CANVAS_DIMENSIONS = 32767;
    const MAX_CANVAS_AREA = 472907776;
    if (canvasWidth > MAX_CANVAS_DIMENSIONS || canvasHeight > MAX_CANVAS_DIMENSIONS)
      throw new Error('Cannot take screenshot larger than ' + MAX_CANVAS_DIMENSIONS);
    if (canvasWidth * canvasHeight > MAX_CANVAS_AREA)
      throw new Error('Cannot take screenshot with more than ' + MAX_CANVAS_AREA + ' pixels');

    let snapshot;
    while (!snapshot) {
      try {
        //TODO(fission): browsingContext will change in case of cross-group navigation.
        snapshot = await browsingContext.currentWindowGlobal.drawSnapshot(
          rect,
          scale,
          "rgb(255,255,255)"
        );
      } catch (e) {
        // The currentWindowGlobal.drawSnapshot might throw
        // NS_ERROR_LOSS_OF_SIGNIFICANT_DATA if called during navigation.
        // wait a little and re-try.
        await new Promise(x => setTimeout(x, 50));
      }
    }

    // Firefox 152 removed `ownerGlobal`; `topChromeWindow` is already the chrome window.
    const win = browsingContext.topChromeWindow;
    const canvas = win.document.createElementNS('http://www.w3.org/1999/xhtml', 'canvas');
    canvas.width = canvasWidth;
    canvas.height = canvasHeight;
    try {
      let ctx = canvas.getContext('2d');
      ctx.drawImage(snapshot, 0, 0);

      if (mimeType === 'image/jpeg' || mimeType === 'image/webp') {
        quality ??= mimeType === 'image/webp' ? 100 : 80;
        if (quality < 0 || quality > 100)
          throw new Error('Quality must be an integer value between 0 and 100; received ' + quality);
        quality /= 100;
      } else {
        quality = undefined;
      }
      const dataURL = canvas.toDataURL(mimeType, quality);
      return { data: dataURL.substring(dataURL.indexOf(',') + 1) };
    } finally {
      // The canvas is garbage until a GC, and on Windows its backing store stayed
      // committed until the browser closed (#959). A zero size frees it now.
      snapshot.close();
      canvas.width = canvas.height = 0;
    }
  }

  async ['Page.getContentQuads'](options) {
    let host = this._hostForFrame(options.frameId);
    let {quads} = await host.page.send('getContentQuads', options);
    // From the iframe's viewport out to the page's.
    while (host.frameHost) {
      const embedder = this._embedderHost(host);
      ({quads} = await embedder.page.send('mapQuadsFromFrame', {frameId: host.frameHost.frameId(), quads}));
      host = embedder;
    }
    return {quads};
  }

  async ['Page.navigate']({frameId, url, referer}) {
    const browsingContext = this._pageTarget.frameIdToBrowsingContext(frameId);
    let sameDocumentNavigation = false;
    try {
      const uri = NetUtil.newURI(url);
      // This is the same check that verifes browser-side if this is the same-document navigation.
      // See CanonicalBrowsingContext::SupportsLoadingInParent.
      sameDocumentNavigation = browsingContext.currentURI && uri.hasRef && uri.equalsExceptRef(browsingContext.currentURI);
    } catch (e) {
      throw new Error(`Invalid url: "${url}"`);
    }
    let referrerURI = null;
    let referrerInfo = null;
    if (referer) {
      try {
        referrerURI = NetUtil.newURI(referer);
        const ReferrerInfo = Components.Constructor(
          '@mozilla.org/referrer-info;1',
          'nsIReferrerInfo',
          'init'
        );
        referrerInfo = new ReferrerInfo(Ci.nsIReferrerInfo.UNSAFE_URL, true, referrerURI);
      } catch (e) {
        throw new Error(`Invalid referer: "${referer}"`);
      }
    }

    let navigationId;
    const unsubscribe = helper.addObserver((browsingContext, topic, loadIdentifier) => {
      navigationId = helper.toProtocolNavigationId(loadIdentifier);
    }, 'juggler-navigation-started-browser');
    const navigationURI = Services.io.newURI(url);
    // Camoucat: a top-level load starts its connection before the content
    // process asks, as stock's own loads do (RemoteWebNavigation's
    // _speculativeConnect). Without it the page's navigation timing showed a
    // fresh lookup and connect after fetchStart, where a typed or clicked load
    // in stock has them before it.
    if (!browsingContext.parent && (navigationURI.schemeIs('http') || navigationURI.schemeIs('https'))) {
      try {
        const principal = Services.scriptSecurityManager.createContentPrincipal(
            navigationURI, browsingContext.originAttributes);
        // The callbacks give the connection the tab's load context, as stock's do.
        const callbacks = {
          QueryInterface: ChromeUtils.generateQI(['nsIInterfaceRequestor']),
          getInterface(iid) {
            if (iid.equals(Ci.nsILoadContext))
              return browsingContext;
            throw Components.Exception('', Cr.NS_ERROR_NO_INTERFACE);
          },
        };
        Services.io.speculativeConnect(navigationURI, principal, callbacks, false);
      } catch (e) {
        // As in stock: a URI that cannot be pre-connected just loads.
      }
    }
    browsingContext.loadURI(navigationURI, {
      triggeringPrincipal: Services.scriptSecurityManager.getSystemPrincipal(),
      loadFlags: Ci.nsIWebNavigation.LOAD_FLAGS_IS_LINK,
      referrerInfo,
      // postData: null,
      // headers: null,
      // Fake user activation.
      hasValidUserGestureActivation: true,
    });
    unsubscribe();
    // Camoucat: a URL loaded from the address bar hands focus to the page
    // (UrlbarParentController.focusBrowser). Without it a window that opened on
    // about:blank keeps focus in its chrome, and once the load moves the tab to
    // a content process that process never learns it is the active tab:
    // requestPointerLock() rejected "The document is not focused." where stock
    // reaches its gesture check.
    const linkedBrowser = this._pageTarget.linkedBrowser();
    if (!browsingContext.parent && linkedBrowser === linkedBrowser.ownerDocument?.defaultView?.gBrowser?.selectedBrowser)
      linkedBrowser.focus();

    return {
      navigationId: sameDocumentNavigation ? null : navigationId,
    };
  }

  async ['Page.goBack']({}) {
    const browsingContext = this._pageTarget.linkedBrowser().browsingContext;
    // Camoucat: canGoBack is the BACK BUTTON's answer -- with
    // browser.navigation.requireUserInteraction (Firefox's default) it reports
    // false when every entry behind this one was pushed without the user
    // touching the page, because the button skips those. goBack() itself does
    // not skip them, and neither does history.back(). Ask the question the
    // traversal actually answers, as Marionette does (driver.sys.mjs).
    const embedder = browsingContext.embedderElement;
    const canGoBack = embedder?.canGoBackIgnoringUserInteraction ?? embedder?.canGoBack;
    if (!canGoBack)
      return { success: false };
    browsingContext.goBack();
    return { success: true };
  }

  async ['Page.goForward']({}) {
    const browsingContext = this._pageTarget.linkedBrowser().browsingContext;
    if (!browsingContext.embedderElement?.canGoForward)
      return { success: false };
    browsingContext.goForward();
    return { success: true };
  }

  async ['Page.reload']() {
    await this._pageTarget.activateAndRun(() => {
      const browser = this._pageTarget._tab.linkedBrowser;
      // Camoucat: Firefox 146's Browser:Reload command is a no-op on about:blank
      // (no history entry to reload). Fall back to a forced reloadWithFlags via
      // browsingContext so the load event still fires and init scripts run.
      try {
        const uri = browser.currentURI?.spec;
        if (uri === 'about:blank' || !uri) {
          const bc = browser.browsingContext;
          if (bc && typeof bc.reload === 'function') {
            const Ci = Components.interfaces;
            bc.reload(Ci.nsIWebNavigation.LOAD_FLAGS_NONE);
            return;
          }
        }
      } catch (e) {
        dump(`juggler: reload-fallback failed: ${e}\n`);
      }
      const doc = browser.ownerDocument;
      doc.getElementById('Browser:Reload').doCommand();
    });
  }

  async ['Page.describeNode'](options) {
    return await this._hostForFrame(options.frameId).page.send('describeNode', options);
  }

  async ['Page.scrollIntoViewIfNeeded'](options) {
    let host = this._hostForFrame(options.frameId);
    await host.page.send('scrollIntoViewIfNeeded', options);
    if (!host.frameHost)
      return;
    let {quads} = await host.page.send('getContentQuads', options);
    while (host.frameHost) {
      const frameId = host.frameHost.frameId();
      const embedder = this._embedderHost(host);
      await embedder.page.send('scrollFrameRectIntoView', {frameId, rect: boundingRect(quads)});
      ({quads} = await embedder.page.send('mapQuadsFromFrame', {frameId, quads}));
      host = embedder;
    }
  }

  async ['Page.setInitScripts']({ scripts }) {
    rejectWebSocketRouteInitScripts(scripts);
    return await this._pageTarget.setInitScripts(scripts);
  }

  // Camoucat: Firefox's content process drops user input that reaches a
  // document before its input gate opens: dom.input_events.security.
  // minTimeElapsedInMS (100) after readyState became "loading" and
  // minNumTicks (3) refresh ticks (PresShell::CanHandleUserInputEvents,
  // nsPresContext::UserInputEventsAllowed). A wheel turned right after goto
  // lost its first notches there, while mouse and key events, flagged
  // synthesized-for-tests, got through early: trusted input no person's
  // Firefox delivers. Input waits for the gate instead, so it lands, and lands
  // when a person's could.
  async _awaitUserInputGate() {
    const windowGlobal = this._pageTarget.linkedBrowser()?.browsingContext?.currentWindowGlobal;
    await Promise.all([
      this._userInputGateOf(windowGlobal, this._pageHost),
      // Each process's root document has a gate of its own.
      ...[...this._hosts.values()].filter(({frameHost}) => frameHost.isReported())
        .map(host => this._userInputGateOf(host.frameHost.windowGlobal(), host)),
    ]);
  }

  async _userInputGateOf(windowGlobal, host) {
    if (windowGlobal && this._userInputGateOpen.has(windowGlobal))
      return;
    try {
      const opened = host.page.send('awaitUserInputGate');
      await (host.frameHost ? host.frameHost.settled(opened) : opened);
    } catch (e) {
      return;
    }
    if (windowGlobal)
      this._userInputGateOpen.add(windowGlobal);
  }

  // Camoucat: a driven page stays focused and active (content/main.js), so
  // keyboard input does not have to raise its window or select its tab first.
  // Page.bringToFront still does that for callers that ask for it.
  _isFrontPage() {
    const browser = this._pageTarget.linkedBrowser();
    const win = browser?.documentGlobal || browser?.ownerGlobal;
    return !!win && Services.focus.activeWindow === win && win.gBrowser?.selectedBrowser === browser;
  }

  async _focusFrontPage() {
    const browser = this._pageTarget.linkedBrowser();
    browser.focus();
    const deadline = Date.now() + 1000;
    while (!this._isFrontPage() && Date.now() < deadline)
      await new Promise(resolve => setTimeout(resolve, 10));
    // A late window activation can move focus to the chrome; put it back.
    if (this._isFrontPage() && Services.focus.focusedElement !== browser)
      browser.focus();
  }

  async ['Page.dispatchKeyEvent'](params) {
    this._holdKey(params);
    return await this._dispatchKeyEvent(params);
  }

  async _dispatchKeyEvent({type, keyCode, code, key, repeat, location, text}, held = null) {
    await this._awaitUserInputGate();
    // A repeat is the OS's while the key is still the one it repeats.
    if (held && this._heldKey !== held)
      return;
    // key events don't fire if we are dragging.
    if (this._isDragging) {
      if (type === 'keydown' && key === 'Escape') {
        await this._dispatchDragEvent({type: 'dragover', ...this._lastMousePosition, modifiers: 0});
        await this._dragHost.page.send('dispatchDragEvent', {type: 'dragend'});
        this._isDragging = false;
      }
      return;
    }
    const host = await this._focusedHost();
    return await host.page.send('dispatchKeyEvent', {type, keyCode, code, key, repeat, location, text});
  }

  async ['Page.dispatchTouchEvent'](options) {
    await this._awaitUserInputGate();
    // Fingers belong to the frame the first of them came down on.
    const [first] = options.touchPoints;
    if (options.type === 'touchStart' && first) {
      const {host, x, y} = await this._hostAtPoint(first.x, first.y);
      this._touch = {host, dx: x - first.x, dy: y - first.y};
    }
    const {host, dx, dy} = this._touch ?? {host: this._pageHost, dx: 0, dy: 0};
    return await host.page.send('dispatchTouchEvent', {
      ...options,
      touchPoints: options.touchPoints.map(point => ({...point, x: point.x + dx, y: point.y + dy})),
    });
  }

  async ['Page.dispatchTapEvent'](options) {
    await this._awaitUserInputGate();
    const {host, x, y} = await this._hostAtPoint(options.x, options.y);
    return await host.page.send('dispatchTapEvent', {...options, x, y});
  }

  // Camoucat: a move is queued in the renderer and reaches the page at the
  // next refresh tick, coalesced with the moves queued since the last one, as
  // a real mouse's are (input-coalescing-parity.patch). Moves are spaced like
  // a 125 Hz mouse's reports, the common rate, so a path given as steps
  // reaches the page as a real mouse's motion does: about two moves per frame
  // in getCoalescedEvents(), one pointerrawupdate each. The page has seen the
  // last move before any other command of this page runs (beforeDispatch).
  async _sendMove(dispatch, watcher, x, y) {
    const wait = this._lastMoveAt + kMoveIntervalMs - Date.now();
    if (wait > 0)
      await new Promise(resolve => setTimeout(resolve, wait));
    // Stamp at send, not after the queue ack. The next move cannot start until
    // this command returns, and that return waits for the ack: stamping after
    // it spaces sends by 8 ms plus the ack, about one move per frame instead
    // of a 125 Hz mouse's two.
    this._lastMoveAt = Date.now();
    // Listen before dispatching, so the tick cannot come first.
    const delivery = new EventWatcher(this._pageEventSink, ['mousemove'], this._pendingEventWatchers);
    const pending = await dispatch.sendQueuedMove(watcher, delivery, x, y);
    // The newest move is the one the coalesced dispatch acks.
    this._moveDelivery?.dispose();
    this._moveDelivery = pending;
    return pending;
  }

  async _moveDelivered() {
    const pending = this._moveDelivery;
    if (!pending)
      return;
    await pending.delivered();
    if (this._moveDelivery === pending)
      this._moveDelivery = null;
    pending.dispose();
  }

  // Called by the protocol session before each command of this page. Any
  // command but another move waits until the page has the last move, so what
  // a caller does after page.mouse.move() sees the move.
  //
  // Mouse commands also join the input chain in the order they arrived. Each
  // one has waits of its own before it gets there (the move's delivery, the
  // input gate), and a release that cleared them first was dispatched before
  // its press: the page saw mouseup, then mousedown, and no click
  // (near-edge-mouse-deadlock.py cold pages, ~1 in 3 runs once mousedown
  // waited a dwell). A command takes its turn here, synchronously on arrival,
  // and hands it on once it is queued on the chain (_mouseTurnTaken).
  async beforeDispatch(method, params) {
    if (method === 'Page.dispatchMouseEvent') {
      const previous = this._mouseTurn;
      let handOn;
      this._mouseTurn = new Promise(resolve => handOn = resolve);
      this._mouseTurns.set(params, handOn);
      await previous;
      if (params.type === 'mousemove')
        return;
    }
    await this._moveDelivered();
  }

  // The command's turn is over: the next mouse command may join the chain.
  _mouseTurnTaken(params) {
    const handOn = this._mouseTurns.get(params);
    this._mouseTurns.delete(params);
    handOn?.();
  }

  async ['Page.dispatchMouseEvent'](params) {
    try {
      return await this._dispatchMouseEvent(params);
    } finally {
      this._mouseTurnTaken(params);
    }
  }

  async _dispatchMouseEvent(params) {
    const {type, x, y, button, clickCount, modifiers, buttons} = params;
    await this._awaitUserInputGate();
    const win = this._pageTarget._window;
    const eventArgs = {button, clickCount, modifiers, buttons};
    const sendEvents = async (types, at = {x, y}) => {
      // 1. Scroll element to the desired location first; the coordinates are relative to the element.
      this._pageTarget._linkedBrowser.scrollRectIntoViewIfNeeded(x, y, 0, 0);
      // 2. Make sure compositor is flushed after scrolling.
      if (win.windowUtils.flushApzRepaints())
        await helper.awaitTopicWithin('apz-repaints-flushed', kAckDeadlineMs);
      // 3. Get element's bounding box in the browser after the scroll is completed.
      //    MouseDispatch owns every conversion from these relative coordinates to
      //    absolute ones, and every wait for a renderer ack.
      //
      //    Camoucat: measured AFTER the await above, synchronously before the
      //    dispatch. The rect was previously taken before it, and the chrome can
      //    change height during that wait (the toolbar grows 1 px when a
      //    startup addon's button lands): a relative y of 0 then dispatched at
      //    the stale top, one row above the content, arrived in the renderer as
      //    an exit event at client y == -1, produced no ack, and the page saw no
      //    mousemove (tests/playwright/patches/near-edge-mouse-deadlock.py, ~1 in 25 runs).
      const dispatch = MouseDispatch.forBrowser(win, this._pageTarget._linkedBrowser, eventArgs);

      // A move is acked when the renderer queues it (mousequeued); _sendMove
      // tracks when the page gets it (mousemove, at the refresh tick).
      const acks = types.includes('mousemove') ? [...types, 'mousequeued'] : types;
      const watcher = new EventWatcher(this._pageEventSink, acks, this._pendingEventWatchers);
      const promises = [];
      for (const eventType of types) {
        if (eventType === 'mousemove') {
          promises.push(this._sendMove(dispatch, watcher, at.x, at.y));
        } else {
          promises.push(dispatch.sendAcked(watcher, eventType, at.x, at.y));
        }
      }
      await Promise.all(promises);
      await watcher.dispose();
    };

    // We must switch to proper tab in the tabbed browser so that
    // 1. Event is dispatched to a proper renderer.
    // 2. We receive an ack from the renderer for the dispatched event.
    const dispatched = this._pageTarget.activateAndRun(async () => {
      this._pageTarget.ensureContextMenuClosed();
      // If someone asks us to dispatch mouse event outside of viewport, then we normally would drop it.
      const dispatch = MouseDispatch.forBrowser(win, this._pageTarget._linkedBrowser, eventArgs);
      if (!dispatch.isInViewport(x, y)) {
        if (type !== 'mousemove')
          return;

        // A special hack: if someone tries to do `mousemove` outside of
        // viewport coordinates, then move the mouse off from the Web Content.
        // This way we can eliminate all the hover effects.
        dispatch.parkOffContent();
        // Camoucat: the pointer really moved (off content), so forget the tracked
        // position. Otherwise a later move back to the same coordinates was
        // treated as a no-op and skipped, and the following mousedown made the
        // pointer re-enter content with the button already down -- pointerover /
        // pointerenter / mouseover carried buttons=1 and pressure=0.5, which a
        // real mouse never does (measured 2026-09-14 against XTEST input).
        this._lastTrackedPos = { x: NaN, y: NaN, at: { x: NaN, y: NaN } };
        this._pointerMoved({ x: NaN, y: NaN });
        return;
      }

      if (type === 'mousedown') {
        if (this._isDragging)
          return;

        // Camoucat: Windows shows the context menu on button RELEASE, so the
        // contextmenu event arrives after mouseup with buttons=0; GTK and macOS
        // fire it on press. Follow the claimed OS (measured 2026-09-14: stock
        // Windows contextmenu.buttons=0, camoucat 2).
        const eventNames = (button === 2 && !this._contextMenuOnMouseUp()) ? ['mousedown', 'contextmenu'] : ['mousedown'];
        const at = this._pressPoint(x, y);
        eventArgs.clickCount = this._countPress(button, at);
        await sendEvents(eventNames, at);
        return;
      }

      if (type === 'mousemove') {
        this._lastMousePosition = { x, y };
        await this._settleDrag(false);
        if (this._isDragging && !this._dragSkipsMove()) {
          this._dragMotion(dispatch, x, y);
          const watcher = new EventWatcher(this._pageEventSink, ['dragover'], this._pendingEventWatchers);
          // A motion fires `drag` at the source, then dragover at the target,
          // as GTK's drag session does. The dragover before a drop is not a
          // motion and has no `drag` (measured on X11 against stock 158.0.1).
          await this._dispatchDragEvent({type: 'drag', x, y, modifiers});
          if (await this._dispatchDragEvent({type: 'dragover', x, y, modifiers}))
            await watcher.ensureEvents(['dragover']);
          watcher.dispose();
          return;
        }

        // Skip a zero-displacement mousemove. When the destination rounds to the
        // pixel the pointer is already on, the widget generates no eMouseMove, so
        // the juggler-mouse-event-hit-renderer notification never fires and the
        // sendEvents() call below awaits an ack that will never arrive. Because
        // input dispatch is serialized on activateAndRun()'s process-global chain,
        // that one stuck await wedges EVERY later input event for the life of the
        // page. Reproduces on a stock build as the first action:
        //     await page.mouse.move(0, 0);   // cursor starts at 0,0 -> no-op -> hang
        // A no-op move has nothing to dispatch anyway (_placeMove).
        const at = this._placeMove(dispatch, x, y);
        if (!at)
          return;
        const watcher = new EventWatcher(this._pageEventSink, ['dragstart', 'juggler-drag-finalized'], this._pendingEventWatchers);
        await sendEvents(['mousemove'], at);
        this._lastTrackedPos = { x, y, at };
        this._pointerMoved(at);
        // A move with a button held may start a drag, which the page decides
        // when the move reaches it, at the refresh tick.
        if (buttons)
          await this._moveDelivered();

        // The order of events after 'mousemove' is sent:
        // 1. [dragstart] - might or might NOT be emitted
        // 2. [mousemove] - always emitted. Awaited above when a button is held.
        // 3. [juggler-drag-finalized] - only emitted if dragstart was emitted.

        if (watcher.hasEvent('dragstart')) {
          this._dragWatcher = watcher;
          await this._settleDrag(false);
        } else {
          watcher.dispose();
        }
        return;
      }

      if (type === 'mouseup') {
        await this._settleDrag(true);
        if (this._isDragging) {
          this._dragMotion(dispatch, x, y);
          const watcher = new EventWatcher(this._pageEventSink, ['dragover'], this._pendingEventWatchers);
          const over = await this._dispatchDragEvent({type: 'dragover', x, y, modifiers});
          await this._dispatchDragEvent({type: 'drop', x, y, modifiers});
          await this._dragHost.page.send('dispatchDragEvent', {type: 'dragend', x, y, modifiers});
          // The pointer comes back to the window with the button still held.
          if (this._dragHasPointer)
            MouseDispatch.forBrowser(win, this._pageTarget._linkedBrowser, {...eventArgs, buttons: 1}).enterWindow(x, y);
          // NOTE:
          // - 'drop' event might not be dispatched at all, depending on dropAction.
          // - 'dragend' event might not be dispatched at all, if the source element was removed
          //   during drag. However, it'll be dispatched synchronously in the renderer.
          if (over)
            await watcher.ensureEvents(['dragover']);
          watcher.dispose();
          this._isDragging = false;
        } else {
          const eventNames = (button === 2 && this._contextMenuOnMouseUp()) ? ['mouseup', 'contextmenu'] : ['mouseup'];
          const at = this._pressPoint(x, y);
          eventArgs.clickCount = this._clicks.count;
          this._clicks.up = this._devicePoint(at);
          await sendEvents(eventNames, at);
        }
        return;
      }
    }, { muteNotificationsPopup: true });
    // activateAndRun() queued the slot synchronously: the next command's slot
    // now comes after this one.
    this._mouseTurnTaken(params);
    await dispatched;
  }

  // Sends a drag event to the frame under the pointer if the drag is in its
  // process, and returns whether it was.
  async _dispatchDragEvent({type, x, y, modifiers}) {
    const target = await this._hostAtPoint(x, y);
    if (target.host !== this._dragHost)
      return false;
    return await target.host.page.send('dispatchDragEvent', {type, x: target.x, y: target.y, modifiers});
  }

  // Whether the drag a mousemove started has a drag session. Waited for a
  // deadline per input event, not the whole slot; an answer that arrives later
  // still decides the next event, so a busy page's drag still drops. Mouseup
  // ends the gesture: no answer by then means no drag session.
  async _settleDrag(final) {
    const watcher = this._dragWatcher;
    if (!watcher)
      return;
    const finalized = await watcher.ensureEventWithin('juggler-drag-finalized', kAckDeadlineMs);
    if (!finalized && !final)
      return;
    this._dragWatcher = null;
    watcher.dispose();
    this._isDragging = !!finalized?.dragSessionStarted;
    this._dragMoves = 0;
    this._dragHasPointer = false;
  }

  // GTK hands the pointer to a new drag session one move late: the move after
  // the one that fired dragstart still reaches the page as a mousemove with the
  // button held (measured on X11 against stock 158.0.1). Windows and macOS are
  // not measured, so they keep dragging from the first move.
  _dragSkipsMove() {
    return Services.appinfo.widgetToolkit === 'gtk' && this._dragMoves++ === 0;
  }

  // The first drag motion takes the pointer from the window, as a GTK drag
  // session's grab does: a widget exit, so the drag starts with nothing hovered
  // and the next move after the drop reports no movement.
  _dragMotion(dispatch, x, y) {
    if (this._dragHasPointer || Services.appinfo.widgetToolkit !== 'gtk')
      return;
    this._dragHasPointer = true;
    dispatch.leaveWindow(x, y);
  }

  // Camoucat: the point a move to (x, y) puts the pointer on, or null when it
  // would not move it. Playwright sends whole CSS pixels. A Windows mouse at a
  // display scale above 1 sits on a device pixel inside one, and steps between
  // them as a mousemove without movement; Windows never repeats a position. A
  // Mac repeats it (docs/input-dispatch.md, "Device pixels").
  _placeMove(dispatch, x, y) {
    const last = this._lastTrackedPos;
    if (this._identityIs('Mac', 'Darwin'))
      return { x, y };
    if (!this._identityIs('Win', 'WINNT')) {
      if (Math.round(x) !== Math.round(last.x) || Math.round(y) !== Math.round(last.y))
        return { x, y };
      this._lastTrackedPos = { x, y, at: { x, y } };
      return null;
    }
    const same = Math.floor(x) === Math.floor(last.x) && Math.floor(y) === Math.floor(last.y);
    const points = dispatch.devicePointsIn(x, y).filter(p => !same || p.x !== last.at.x || p.y !== last.at.y);
    return points.length ? points[Math.floor(Math.random() * points.length)] : null;
  }

  // Camoucat: a press where the pointer is, when it is in the pixel asked for.
  _pressPoint(x, y) {
    const last = this._lastTrackedPos;
    return Math.floor(x) === Math.floor(last.x) && Math.floor(y) === Math.floor(last.y) ? last.at : { x, y };
  }

  _contextMenuOnMouseUp() {
    return this._identityIs('Win', 'WINNT');
  }

  _identityOS() {
    if (this._identityIs('Win', 'WINNT'))
      return 'windows';
    return this._identityIs('Mac', 'Darwin') ? 'macos' : 'linux';
  }

  _devicePoint(at) {
    const scale = this._pageTarget._window.devicePixelRatio;
    return { x: Math.round(at.x * scale), y: Math.round(at.y * scale) };
  }

  // Camoucat: the click count the OS gives a press at `at`; the client's
  // clickCount is Playwright's guess at it. Checked against every press in
  // people's recordings (docs/input-dispatch.md, "Click count").
  _countPress(button, at) {
    const c = this._clicks;
    const p = this._devicePoint(at);
    const os = this._identityOS();
    const near = (q, d) => !!q && Math.abs(p.x - q.x) < d && Math.abs(p.y - q.y) < d;
    const soon = button === c.button && Date.now() - c.downAt < kOsInput[os].clickMs;
    if (os === 'windows') {
      // Windows reports a press by the last single press as a double click;
      // Firefox counts up any other press near the last release.
      if (soon && near(c.single, 2)) {
        c.count = 2;
        c.single = null;
      } else {
        c.count = soon && near(c.up, 4) ? c.count + 1 : 1;
        c.single = p;
      }
    } else if (os === 'macos') {
      c.count = soon && near(c.down, 3 * this._pageTarget._window.devicePixelRatio) ? c.count + 1 : 1;
    } else {
      c.count = soon && near(c.down, 6) && c.count < 3 ? c.count + 1 : 1;
    }
    Object.assign(c, { button, downAt: Date.now(), down: p });
    return c.count;
  }

  // Firefox on Windows starts the count again when the pointer leaves the
  // last release's double-click box.
  _pointerMoved(at) {
    const c = this._clicks;
    const p = this._devicePoint(at);
    if (this._identityOS() === 'windows' && !(c.up && Math.abs(p.x - c.up.x) < 4 && Math.abs(p.y - c.up.y) < 4))
      c.count = 0;
  }

  // Camoucat: the OS repeats the last key pressed while it is held, and a key
  // up or another key stops it; a modifier that does not repeat leaves it.
  _holdKey(params) {
    const {type, key, repeat} = params;
    if (type === 'keyup') {
      if (this._heldKey?.key === key)
        this._heldKey = null;
      return;
    }
    const os = kOsInput[this._identityOS()];
    if ((repeat && this._heldKey?.key === key) || (kModifierKeys.has(key) && !os.modifiersRepeat))
      return;
    const held = this._heldKey = { key };
    // The OS sends a repeat every repeatEveryMs from start, and Firefox skips
    // one sent while the page was still handling the last
    // (BrowserChild::SkipRepeatedKeyEvent). A busy or late page gets the next
    // repeat on the OS's schedule, never a burst of the ones it missed.
    const start = Date.now() + os.repeatDelayMs;
    const due = () => Math.max(0, Math.ceil((Date.now() - start) / os.repeatEveryMs));
    const next = k => setTimeout(async () => {
      if (this._heldKey !== held)
        return;
      try {
        await this._dispatchKeyEvent({...params, repeat: true}, held);
      } catch (e) {
        // The page is gone or no longer takes keys: nothing is held there.
        if (this._heldKey === held)
          this._heldKey = null;
        return;
      }
      next(Math.max(k + 1, due()));
    }, Math.max(0, start + k * os.repeatEveryMs - Date.now()));
    next(0);
  }

  _identityIs(platformPrefix, hostOS) {
    let platform = '';
    try { platform = ChromeUtils.camouGetString('navigator.platform') || ''; } catch (e) {}
    if (platform)
      return platform.startsWith(platformPrefix);
    return Services.appinfo.OS === hostOS;
  }

  // Camoucat: one call is one wheel event, sent as soon as the input chain
  // allows, with no delay or split of the browser's own (docs/input-dispatch.md).
  // A wheel turns in whole notches, so no event has a pixel delta:
  //  - Windows / Linux identity: deltaMode line, 3 lines and a native tick per
  //    notch (wheelDelta -120 each), 100 px = 1 notch, rounded, at least one
  //    on a moving axis. A call worth several notches is ONE event carrying
  //    all of them, which Firefox delivers when Windows reports a
  //    WM_MOUSEWHEEL of n x WHEEL_DELTA or GTK a smooth scroll of delta n.
  //  - macOS identity: one event of round(px / 16) lines, at least one, as
  //    macOS reports a wheel frame; no native ticks.
  // A driver that wants a person's wheel sends one call per event, at that
  // event's time.
  async ['Page.dispatchWheelEvent']({x, y, button, deltaX, deltaY, deltaZ, modifiers }) {
    await this._awaitUserInputGate();
    const macOS = this._identityIs('Mac', 'Darwin');
    const toLines = delta => {
      if (!delta)
        return 0;
      const units = macOS ? Math.abs(delta) / kPxPerMacLine : Math.abs(delta) / kPxPerNotch;
      return Math.sign(delta) * Math.max(1, Math.round(units)) * (macOS ? 1 : kLinesPerNotch);
    };
    const linesX = toLines(deltaX);
    const linesY = toLines(deltaY);
    await this._pageTarget.activateAndRun(async () => {
      this._pageTarget.ensureContextMenuClosed();

      // 1. Scroll element to the desired location first; the coordinates are relative to the element.
      this._pageTarget._linkedBrowser.scrollRectIntoViewIfNeeded(x, y, 0, 0);
      // 2. Make sure compositor is flushed after scrolling.
      const win = this._pageTarget._window;
      if (win.windowUtils.flushApzRepaints())
        await helper.awaitTopicWithin('apz-repaints-flushed', kAckDeadlineMs);
      // 3. Measure at dispatch, after the await, like Page.dispatchMouseEvent:
      //    a wheel at relative y == 0 would otherwise land on the
      //    chrome/content boundary and scroll the tab strip.
      MouseDispatch.forBrowser(win, this._pageTarget._linkedBrowser, {modifiers}).sendWheel(x, y, {
        deltaX: linesX,
        deltaY: linesY,
        deltaZ: deltaZ || 0,
        deltaMode: 1 /* WheelEvent.DOM_DELTA_LINE */,
        lineOrPageDeltaX: linesX,
        lineOrPageDeltaY: linesY,
        nativeNotches: !macOS,
      });
    }, { muteNotificationsPopup: true });
  }

  async ['Page.insertText'](options) {
    await this._awaitUserInputGate();
    const host = await this._focusedHost();
    return await host.page.send('insertText', options);
  }

  async ['Page.crash'](options) {
    return await this._pageHost.page.send('crash', options);
  }

  async ['Page.handleDialog']({dialogId, accept, promptText}) {
    const dialog = this._pageTarget.dialog(dialogId);
    if (!dialog)
      throw new Error('Failed to find dialog with id = ' + dialogId);
    if (accept)
      dialog.accept(promptText);
    else
      dialog.dismiss();
  }

  async ['Page.setInterceptFileChooserDialog']({ enabled }) {
    return await this._pageTarget.setInterceptFileChooserDialog(enabled);
  }

  async ['Page.startScreencast'](options) {
    return await this._pageTarget.startScreencast(options);
  }

  async ['Page.screencastFrameAck'](options) {
    await this._pageTarget.screencastFrameAck(options);
  }

  async ['Page.stopScreencast'](options) {
    await this._pageTarget.stopScreencast(options);
  }

  async ['Page.sendMessageToWorker']({workerId, message}) {
    const worker = this._workers.get(workerId);
    if (!worker)
      throw new Error('ERROR: cannot find worker with id ' + workerId);
    return await worker.sendMessage(JSON.parse(message));
  }
}
