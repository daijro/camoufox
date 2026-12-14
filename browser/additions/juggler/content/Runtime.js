/* This Source Code Form is subject to the terms of the Mozilla Public
 * License, v. 2.0. If a copy of the MPL was not distributed with this
 * file, You can obtain one at http://mozilla.org/MPL/2.0/. */

"use strict";
// Note: this file should be loadabale with eval() into worker environment.
// Avoid Components.*, ChromeUtils and global const variables.

if (!this.Debugger) {
  // Worker has a Debugger defined already.
  const {addDebuggerToGlobal} = ChromeUtils.importESModule("moz-src:///devtools/platform/jsdebugger.sys.mjs");
  addDebuggerToGlobal(Components.utils.getGlobalForObject(globalThis));
}

// A page's frames may be spread over several processes, and the driver names an
// execution context by its id alone.
const idPrefix = typeof Services === 'undefined' ? 'id-' : `id-${Services.appinfo.processID}-`;
let lastId = 0;
function generateId() {
  return idPrefix + (++lastId);
}

const consoleLevelToProtocolType = {
  'dir': 'dir',
  'log': 'log',
  'debug': 'debug',
  'info': 'info',
  'error': 'error',
  'warn': 'warning',
  'dirxml': 'dirxml',
  'table': 'table',
  'trace': 'trace',
  'clear': 'clear',
  'group': 'startGroup',
  'groupCollapsed': 'startGroupCollapsed',
  'groupEnd': 'endGroup',
  'assert': 'assert',
  'profile': 'profile',
  'profileEnd': 'profileEnd',
  'count': 'count',
  'countReset': 'countReset',
  'time': null,
  'timeLog': 'timeLog',
  'timeEnd': 'timeEnd',
  'timeStamp': 'timeStamp',
};

const disallowedMessageCategories = new Set([
  'XPConnect JavaScript',
  'component javascript',
  'chrome javascript',
  'chrome registration',
  'XBL',
  'XBL Prototype Handler',
  'XBL Content Sink',
  'xbl javascript',
]);

// Camoucat: does this Runtime.callFunction carry a `mw:`-prefixed script?
//
// The typeof guard matters: Runtime.js is also eval'd into worker globals,
// where ChromeUtils does not exist, and worker evaluation must not trip over
// the main-world path at all.
// Camoucat: report a bad `mw:` request the way an in-page exception is
// reported, so the message survives Playwright's error rewriting.
function mainWorldFailure(text) {
  return {exceptionDetails: {text}};
}

function isMainWorldRequest(functionDeclaration, args) {
  return typeof ChromeUtils !== 'undefined' &&
      functionDeclaration.includes('utilityScript.evaluate') &&
      args.length > 4 &&
      typeof args[3].value === 'string' &&
      args[3].value.startsWith('mw:');
}

// Camoucat: the main-world half of the `mw:` escape hatch -- a standalone
// equivalent of Playwright's utilityScript.evaluate, compiled inside the page's
// own global.
//
// It has to be a re-implementation rather than a call into Playwright's utility
// script: that script only exists in the worlds Playwright created, and the
// page's real global is deliberately not one of them. The wire format is the
// contract, so this mirrors utilityScript.evaluate and the call-argument
// serializers exactly -- arguments arrive in Playwright's serialized form and
// the result has to go back in it, or the client would misread a returned
// object such as {a: 1} as a serialized array.
//
// Everything here resolves through the page's globals (eval, Object, JSON,
// Array...), so a hostile page can observe or poison main-world evaluation.
// That is inherent to running there and is exactly why the default world is
// isolated and this path is opt-in.
//
// It is written as a real function and stringified at the bottom rather than
// authored as a template literal, so SpiderMonkey parses it when Runtime.js
// loads. A syntax error is then a startup failure instead of a first-`mw:`-call
// failure -- which matters here more than usual, because Playwright rewrites
// callFunction protocol errors into "Execution context was destroyed", so a bad
// wrapper surfaces as a phantom navigation rather than as a syntax error (#631).
// Nothing in the body may close over Runtime.js scope: only the source text
// crosses into the page, and the page's global is where every name resolves.
function mainWorldEvaluate(isFunction, returnByValue, expression, argCount, ...argsAndHandles) {
  // Constructor names, looked up only for a value that is one. Naming the
  // constructors here resolved every lazy typed array class in the page on the
  // first evaluate, out of the order the page's own first use resolves them:
  // the globals moved and Object.getOwnPropertyNames(Int16Array) listed name
  // before length, a visible global-order change.
  const typedArrays = {
    i8: 'Int8Array', ui8: 'Uint8Array', ui8c: 'Uint8ClampedArray',
    i16: 'Int16Array', ui16: 'Uint16Array',
    i32: 'Int32Array', ui32: 'Uint32Array',
    f32: 'Float32Array', f64: 'Float64Array',
    bi64: 'BigInt64Array', bui64: 'BigUint64Array',
  };
  const typedArrayKind = value => {
    let tag;
    try {
      tag = Object.prototype.toString.call(value).slice(8, -1);
    } catch (e) {
      return undefined;
    }
    for (const kind of Object.keys(typedArrays)) {
      if (typedArrays[kind] === tag)
        return value instanceof globalThis[tag] ? kind : undefined;
    }
    return undefined;
  };
  const tagged = (value, name) => {
    try {
      return Object.prototype.toString.call(value) === '[object ' + name + ']';
    } catch (e) {
      return false;
    }
  };

  const parse = (value, refs) => {
    if (Object.is(value, undefined))
      return undefined;
    if (typeof value === 'object' && value) {
      if ('ref' in value)
        return refs.get(value.ref);
      if ('v' in value) {
        if (value.v === 'undefined') return undefined;
        if (value.v === 'null') return null;
        // 0 / 0 and 1 / 0, not NaN and Infinity: those names resolve the
        // page's Number globals (NaN, isNaN, parseInt...) where they are read.
        if (value.v === 'NaN') return 0 / 0;
        if (value.v === 'Infinity') return 1 / 0;
        if (value.v === '-Infinity') return -1 / 0;
        if (value.v === '-0') return -0;
        return undefined;
      }
      if ('d' in value)
        return new Date(value.d);
      if ('u' in value)
        return new URL(value.u);
      if ('bi' in value)
        return BigInt(value.bi);
      if ('e' in value) {
        const error = new Error(value.e.m);
        error.name = value.e.n;
        error.stack = value.e.s;
        return error;
      }
      if ('r' in value)
        return new RegExp(value.r.p, value.r.f);
      if ('a' in value) {
        const result = [];
        refs.set(value.id, result);
        for (const item of value.a)
          result.push(parse(item, refs));
        return result;
      }
      if ('o' in value) {
        const result = {};
        refs.set(value.id, result);
        for (const {k, v} of value.o) {
          if (k === '__proto__')
            continue;
          result[k] = parse(v, refs);
        }
        return result;
      }
      if ('h' in value)
        throw new Error('Main world evaluation cannot accept element or JS handles as arguments.');
      if ('ta' in value) {
        const binary = atob(value.ta.b);
        const bytes = new Uint8Array(binary.length);
        for (let i = 0; i < binary.length; i++)
          bytes[i] = binary.charCodeAt(i);
        return new globalThis[typedArrays[value.ta.k]](bytes.buffer);
      }
    }
    return value;
  };

  const serialize = (value, visited) => {
    if (value && typeof value === 'object') {
      if (typeof Window === 'function' && value instanceof Window)
        return 'ref: <Window>';
      if (typeof Document === 'function' && value instanceof Document)
        return 'ref: <Document>';
      if (typeof Node === 'function' && value instanceof Node)
        return 'ref: <Node>';
    }
    if (typeof value === 'symbol')
      return {v: 'undefined'};
    if (Object.is(value, undefined))
      return {v: 'undefined'};
    if (Object.is(value, null))
      return {v: 'null'};
    if (Object.is(value, 0 / 0))
      return {v: 'NaN'};
    if (Object.is(value, 1 / 0))
      return {v: 'Infinity'};
    if (Object.is(value, -1 / 0))
      return {v: '-Infinity'};
    if (Object.is(value, -0))
      return {v: '-0'};
    if (typeof value === 'boolean' || typeof value === 'number' || typeof value === 'string')
      return value;
    if (typeof value === 'bigint')
      return {bi: value.toString()};
    // By internal class, not instanceof: naming Error, Date, URL or RegExp
    // here resolved those page globals on the first evaluate, and the page's
    // global order then showed it (the global-order regression).
    if (tagged(value, 'Error') || tagged(value, 'DOMException')) {
      const header = value.name + ': ' + value.message;
      const stack = value.stack && value.stack.startsWith(header) ? value.stack : header + '\n' + value.stack;
      return {e: {n: value.name, m: value.message, s: stack}};
    }
    if (tagged(value, 'Date'))
      return {d: value.toJSON()};
    if (tagged(value, 'URL'))
      return {u: value.toJSON()};
    if (tagged(value, 'RegExp'))
      return {r: {p: value.source, f: value.flags}};
    const kind = typedArrayKind(value);
    if (kind) {
      const bytes = new Uint8Array(value.buffer, value.byteOffset, value.byteLength);
      let binary = '';
      for (const byte of bytes)
        binary += String.fromCharCode(byte);
      return {ta: {b: btoa(binary), k: kind}};
    }
    const seen = visited.ids.get(value);
    if (seen)
      return {ref: seen};
    if (tagged(value, 'Array')) {
      const id = ++visited.lastId;
      visited.ids.set(value, id);
      const a = [];
      for (let i = 0; i < value.length; ++i)
        a.push(serialize(value[i], visited));
      return {a, id};
    }
    if (typeof value === 'object') {
      const id = ++visited.lastId;
      visited.ids.set(value, id);
      const o = [];
      for (const name of Object.keys(value)) {
        let item;
        try {
          item = value[name];
        } catch (e) {
          continue;
        }
        if (name === 'toJSON' && typeof item === 'function')
          o.push({k: name, v: {o: [], id: 0}});
        else
          o.push({k: name, v: serialize(item, visited)});
      }
      if (!o.length) {
        try {
          if (typeof value.toJSON === 'function')
            return serialize(value.toJSON(), visited);
        } catch (e) {
        }
      }
      return {o, id};
    }
    // Functions and anything else without a representation.
    return undefined;
  };

  const jsonValue = value => {
    if (value === undefined)
      return undefined;
    try {
      return serialize(value, {ids: new Map(), lastId: 0});
    } catch (e) {
      return undefined;
    }
  };

  const parameters = argsAndHandles.slice(0, argCount).map(arg => parse(arg, new Map()));
  // Indirect eval, so the page sees a plain global-scope evaluation and this
  // function's own locals stay out of the evaluated script's scope. Statements
  // ("if (x) { ... }") evaluate to their completion value, same as Playwright.
  let result = (0, eval)(expression);
  if (isFunction === true)
    result = result(...parameters);
  else if (isFunction !== false && typeof result === 'function')
    result = result(...parameters);
  // Only an object can be a promise: `.then` on a number read Number.prototype
  // and resolved the page's Number globals (isNaN, parseInt...).
  if (result && (typeof result === 'object' || typeof result === 'function') && typeof result.then === 'function')
    return result.then(jsonValue);
  return jsonValue(result);
}

// evaluateFunction() compiles this with `executeInGlobal('(' + text + ')')`, so
// what gets evaluated is a function *expression*, and its binding never reaches
// the page global either way.
//
// The name is dropped on the way out regardless. A named function expression
// puts its name on every stack frame it appears in, and a page that throws
// inside page.evaluate() can read those frames back off error.stack -- so
// keeping it would hand a detector the literal string "mainWorldEvaluate".
// Anonymous is what the page saw before this was a real function, so keep it
// that way. Verified: with the name stripped, output is identical to the
// previous template-literal wrapper, stack frames included.
const MAIN_WORLD_EVALUATE = mainWorldEvaluate.toString().replace(/^function mainWorldEvaluate/, 'function');

class Runtime {
  constructor(isWorker = false) {
    this._debugger = new Debugger();
    // Keep the debuggee realm indistinguishable from one with no debugger
    // attached: without this, having Juggler attached is equivalent to having
    // DevTools open as far as content-visible behaviour is concerned (async
    // stack capture, throw-site stack capture, deoptimized asm.js/wasm).
    this._debugger.invisibleToContent = true;
    this._pendingPromises = new Map();
    this._executionContexts = new Map();
    this._windowToExecutionContext = new Map();
    this._eventListeners = [];
    if (isWorker) {
      this._registerWorkerConsoleHandler();
    } else {
      this._registerConsoleServiceListener(Services);
      this._registerConsoleAPIListener(Services);
    }
    // We can't use event listener here to be compatible with Worker Global Context.
    // Use plain callbacks instead.
    this.events = {
      onConsoleMessage: createEvent(),
      onRuntimeError: createEvent(),
      onErrorFromWorker: createEvent(),
      onExecutionContextCreated: createEvent(),
      onExecutionContextDestroyed: createEvent(),
      onBindingCalled: createEvent(),
    };
  }

  executionContexts() {
    return [...this._executionContexts.values()];
  }

  async evaluate({executionContextId, expression, returnByValue}) {
    const executionContext = this.findExecutionContext(executionContextId);
    if (!executionContext)
      throw new Error('Failed to find execution context with id = ' + executionContextId);
    const exceptionDetails = {};
    let result = await executionContext.evaluateScript(expression, exceptionDetails);
    if (!result)
      return {exceptionDetails};
    if (returnByValue)
      result = executionContext.ensureSerializedToValue(result);
    return {result};
  }

  async callFunction({executionContextId, functionDeclaration, args, returnByValue}) {
    const executionContext = this.findExecutionContext(executionContextId);
    if (!executionContext)
      throw new Error('Failed to find execution context with id = ' + executionContextId);

    // Camoucat: page.evaluate() runs in an isolated world (see FrameTree.js), so
    // page JS state is invisible to it. `page.evaluate('mw:' + script)` is the
    // opt-in escape hatch that runs `script` in the page's own global instead.
    //
    // Playwright hands every evaluation to its utility script as
    // `(utilityScript, ...args) => utilityScript.evaluate(...args)` with
    // args = [utilityScript, isFunction, returnByValue, expression, argCount,
    // ...callArgs]; the prefix is spotted on the expression and the rest of the
    // call is replayed against the main world, so an unprefixed script is
    // untouched by any of this.
    //
    // Anything wrong with the request has to come back as exceptionDetails
    // rather than as a thrown protocol error: Playwright rewrites every
    // callFunction protocol error to "Execution context was destroyed, most
    // likely because of a navigation" (ffExecutionContext.js rewriteError), so a
    // thrown message never reaches the caller. That rewrite is also what made
    // #631 so hard to read -- a syntax error in the old main-world wrapper
    // surfaced as a phantom navigation.
    if (isMainWorldRequest(functionDeclaration, args)) {
      if (!ChromeUtils.camouGetBool('allowMainWorld', false))
        return mainWorldFailure('Main world evaluation is disabled. Launch with main_world_eval=True to use the "mw:" prefix.');
      if (!returnByValue)
        return mainWorldFailure('Main world evaluation cannot return a handle; use page.evaluate() rather than page.evaluate_handle().');
      const mainWorldContext = executionContext.mainWorldContext();
      if (!mainWorldContext)
        return mainWorldFailure('Main world evaluation is only available in the page\'s main execution context.');
      ChromeUtils.camouDebug(`Evaluating in main world: ${args[3].value}`);
      // Replay Playwright's own call shape, minus the utility script handle and
      // minus the prefix. Handles cannot cross the compartment boundary.
      const mainWorldArgs = args.slice(1);
      if (mainWorldArgs.some(arg => arg.objectId))
        return mainWorldFailure('Main world evaluation cannot accept element or JS handles as arguments.');
      mainWorldArgs[2] = {value: args[3].value.substring(3)};
      const exceptionDetails = {};
      const result = await mainWorldContext.evaluateFunction(MAIN_WORLD_EVALUATE, mainWorldArgs, exceptionDetails);
      if (!result)
        return {exceptionDetails};
      return {result: mainWorldContext.ensurePlainToValue(result)};
    }

    const exceptionDetails = {};
    let result = await executionContext.evaluateFunction(functionDeclaration, args, exceptionDetails);
    if (!result)
      return {exceptionDetails};
    if (returnByValue)
      result = executionContext.ensureSerializedToValue(result);
    return {result};
  }

  async getObjectProperties({executionContextId, objectId}) {
    const executionContext = this.findExecutionContext(executionContextId);
    if (!executionContext)
      throw new Error('Failed to find execution context with id = ' + executionContextId);
    return {properties: executionContext.getObjectProperties(objectId)};
  }

  async disposeObject({executionContextId, objectId}) {
    const executionContext = this.findExecutionContext(executionContextId);
    if (!executionContext)
      throw new Error('Failed to find execution context with id = ' + executionContextId);
    return executionContext.disposeObject(objectId);
  }

  _registerConsoleServiceListener(Services) {
    const Ci = Components.interfaces;
    const consoleServiceListener = {
      QueryInterface: ChromeUtils.generateQI([Ci.nsIConsoleListener]),

      observe: message => {
        if (!(message instanceof Ci.nsIScriptError) || !message.outerWindowID ||
            !message.category || disallowedMessageCategories.has(message.category)) {
          return;
        }
        const errorWindow = Services.wm.getOuterWindowWithId(message.outerWindowID);
        const errorLocation = {
          lineNumber: message.lineNumber - 1,
          columnNumber: message.columnNumber - 1,
          url: message.sourceName,
        };
        if (message.category === 'Web Worker' && message.logLevel === Ci.nsIConsoleMessage.error) {
          emitEvent(this.events.onErrorFromWorker, errorWindow, message.message, '' + message.stack, errorLocation);
          return;
        }
        const executionContext = this._windowToExecutionContext.get(errorWindow);
        if (!executionContext) {
          return;
        }
        const typeNames = {
          [Ci.nsIConsoleMessage.debug]: 'debug',
          [Ci.nsIConsoleMessage.info]: 'info',
          [Ci.nsIConsoleMessage.warn]: 'warn',
          [Ci.nsIConsoleMessage.error]: 'error',
        };
        if (!message.hasException) {
          emitEvent(this.events.onConsoleMessage, {
            args: [{
              value: message.message,
            }],
            type: typeNames[message.logLevel],
            executionContextId: executionContext.id(),
            location: {
              lineNumber: message.lineNumber,
              columnNumber: message.columnNumber,
              url: message.sourceName,
            },
          });
        } else {
          emitEvent(this.events.onRuntimeError, {
            executionContext,
            message: message.errorMessage,
            stack: message.stack ? message.stack.toString() : '',
            location: errorLocation,
          });
        }
      },
    };
    Services.console.registerListener(consoleServiceListener);
    this._eventListeners.push(() => Services.console.unregisterListener(consoleServiceListener));
  }

  _registerConsoleAPIListener(Services) {
    const Ci = Components.interfaces;
    const Cc = Components.classes;
    const ConsoleAPIStorage = Cc["@mozilla.org/consoleAPI-storage;1"].getService(Ci.nsIConsoleAPIStorage);
    const onMessage = ({ wrappedJSObject }) => {
      const executionContext = Array.from(this._executionContexts.values()).find(context => {
        // There is no easy way to determine isolated world context and we normally don't write
        // objects to console from utility worlds so we always return main world context here.
        if (context._isIsolatedWorldContext())
          return false;
        const domWindow = context._domWindow;
        try {
          // `windowGlobalChild` might be dead already; accessing it will throw an error, message in a console,
          // and infinite recursion.
          return domWindow && domWindow.windowGlobalChild.innerWindowId === wrappedJSObject.innerID;
        } catch (e) {
          return false;
        }
      });
      if (!executionContext)
        return;
      this._onConsoleMessage(executionContext, wrappedJSObject);
    }
    ConsoleAPIStorage.addLogEventListener(
      onMessage,
      Cc["@mozilla.org/systemprincipal;1"].createInstance(Ci.nsIPrincipal)
    );
    this._eventListeners.push(() => ConsoleAPIStorage.removeLogEventListener(onMessage));
  }

  _registerWorkerConsoleHandler() {
    setConsoleEventHandler(message => {
      const executionContext = Array.from(this._executionContexts.values())[0];
      this._onConsoleMessage(executionContext, message);
    });
    this._eventListeners.push(() => setConsoleEventHandler(null));
  }

  _onConsoleMessage(executionContext, message) {
    const type = consoleLevelToProtocolType[message.level];
    if (!type)
      return;
    const args = message.arguments.map(arg => executionContext.rawValueToRemoteObject(arg));
    emitEvent(this.events.onConsoleMessage, {
      args,
      type,
      executionContextId: executionContext.id(),
      location: {
        lineNumber: message.lineNumber - 1,
        columnNumber: message.columnNumber - 1,
        url: message.filename,
      },
    });
  }

  dispose() {
    for (const tearDown of this._eventListeners)
      tearDown.call(null);
    this._eventListeners = [];
  }

  async _awaitPromise(executionContext, obj, exceptionDetails = {}) {
    if (obj.promiseState === 'fulfilled')
      return {success: true, obj: obj.promiseValue};
    if (obj.promiseState === 'rejected') {
      const debuggee = executionContext._debuggee;
      const options = executionContext._evalOptions({useInnerBindings: true});
      exceptionDetails.text = debuggee.executeInGlobalWithBindings('e.message', {e: obj.promiseReason}, options).return;
      exceptionDetails.stack = debuggee.executeInGlobalWithBindings('e.stack', {e: obj.promiseReason}, options).return;
      return {success: false, obj: null};
    }
    let resolve, reject;
    const promise = new Promise((a, b) => {
      resolve = a;
      reject = b;
    });
    // Keyed by the Debugger.Object, which is unique per promise: Firefox 158
    // removed Debugger.Object.promiseID (bug 2044184).
    this._pendingPromises.set(obj, {resolve, reject, executionContext, exceptionDetails});
    // Firefox 156 removed Debugger.onPromiseSettled (bug 2044167).
    //
    // Camoucat: in a window, react to the promise from here, through the Xray
    // unsafeDereference() hands back. A `p.then(...)` run in the page called
    // whatever the page had put on Promise.prototype.then, and read
    // p.constructor through any getter it had installed: a page could see the
    // driver await its value. Through the Xray, neither runs.
    if (executionContext._domWindow) {
      const settled = () => this._onDebuggerStatement();
      Promise.prototype.then.call(obj.unsafeDereference(), settled, settled);
      return await promise;
    }
    // Workers have no Xrays. As upstream Juggler does, attach reactions inside
    // the debuggee that hit a `debugger;` statement when the promise settles,
    // and sweep the pending promises from onDebuggerStatement.
    if (!this._debugger.onDebuggerStatement)
      this._debugger.onDebuggerStatement = this._onDebuggerStatement.bind(this);
    // The worker's own script can replace Promise.prototype.then. The pending
    // entry is already registered, so a failed attach must remove it and
    // report an evaluation error, or the evaluate would wait forever.
    let attached;
    try {
      attached = executionContext._debuggee.executeInGlobalWithBindings(
          'p.then(() => { debugger; }, () => { debugger; })', {p: obj}, executionContext._evalOptions({useInnerBindings: true}));
    } catch (e) {
      attached = null;
    }
    if (!attached || 'throw' in attached) {
      this._pendingPromises.delete(obj);
      if (!this._pendingPromises.size)
        this._debugger.onDebuggerStatement = undefined;
      exceptionDetails.text =
          'Cannot await promise: failed to observe when it settles';
      return {success: false, obj: null};
    }
    return await promise;
  }

  _onDebuggerStatement() {
    for (const [obj, pendingPromise] of this._pendingPromises) {
      if (obj.promiseState === 'pending')
        continue;
      this._pendingPromises.delete(obj);
      if (obj.promiseState === 'fulfilled') {
        pendingPromise.resolve({success: true, obj: obj.promiseValue});
        continue;
      }
      const debuggee = pendingPromise.executionContext._debuggee;
      const options = pendingPromise.executionContext._evalOptions({useInnerBindings: true});
      pendingPromise.exceptionDetails.text = debuggee.executeInGlobalWithBindings('e.message', {e: obj.promiseReason}, options).return;
      pendingPromise.exceptionDetails.stack = debuggee.executeInGlobalWithBindings('e.stack', {e: obj.promiseReason}, options).return;
      pendingPromise.resolve({success: false, obj: null});
    }
    if (!this._pendingPromises.size)
      this._debugger.onDebuggerStatement = undefined;
  }

  createExecutionContext(domWindow, contextGlobal, auxData) {
    // Note: domWindow is null for workers.
    const context = new ExecutionContext(this, domWindow, contextGlobal, auxData);
    this._executionContexts.set(context._id, context);
    if (domWindow)
      this._windowToExecutionContext.set(domWindow, context);
    emitEvent(this.events.onExecutionContextCreated, context);
    return context;
  }

  findExecutionContext(executionContextId) {
    const executionContext = this._executionContexts.get(executionContextId);
    if (!executionContext)
      throw new Error('Failed to find execution context with id = ' + executionContextId);
    return executionContext;
  }

  // Camoucat: a main-world context is never registered in _executionContexts and
  // no executionContextCreated event is emitted for it, so Playwright does not
  // know it exists. That also means it has to be torn down by hand, without the
  // destroyed event -- announcing the death of a context the client never saw
  // would be worse than saying nothing.
  _destroyMainWorldContext(context) {
    for (const [obj, {reject, executionContext}] of this._pendingPromises) {
      if (executionContext === context) {
        reject(new Error('Execution context was destroyed!'));
        this._pendingPromises.delete(obj);
      }
    }
    if (!this._pendingPromises.size)
      this._debugger.onDebuggerStatement = undefined;
    this._removeDebuggee(context._contextGlobal);
  }

  // The window of a frame that has left can be gone already, and the debugger
  // with it: it then refuses the global, and the rest of the cleanup must run.
  _removeDebuggee(global) {
    try {
      this._debugger.removeDebuggee(global);
    } catch (e) {
    }
  }

  destroyExecutionContext(destroyedContext) {
    if (destroyedContext._mainWorldContext) {
      this._destroyMainWorldContext(destroyedContext._mainWorldContext);
      destroyedContext._mainWorldContext = null;
    }
    for (const [obj, {reject, executionContext}] of this._pendingPromises) {
      if (executionContext === destroyedContext) {
        reject(new Error('Execution context was destroyed!'));
        this._pendingPromises.delete(obj);
      }
    }
    if (!this._pendingPromises.size)
      this._debugger.onDebuggerStatement = undefined;
    this._removeDebuggee(destroyedContext._contextGlobal);
    this._executionContexts.delete(destroyedContext._id);
    if (destroyedContext._domWindow)
      this._windowToExecutionContext.delete(destroyedContext._domWindow);
    emitEvent(this.events.onExecutionContextDestroyed, destroyedContext);
  }
}

// How many driver evaluates are on the stack for a docShell; see
// ExecutionContext.withDriverPopups.
const driverPopupDepth = new WeakMap();

class ExecutionContext {
  constructor(runtime, domWindow, contextGlobal, auxData) {
    this._runtime = runtime;
    this._domWindow = domWindow;
    this._contextGlobal = contextGlobal;
    this._debuggee = runtime._debugger.addDebuggee(contextGlobal);
    this._remoteObjects = new Map();
    this._id = generateId();
    this._auxData = auxData;
    // Camoucat: set by FrameTree on the default world when `allowMainWorld` is
    // on; see mainWorldContext().
    this._resolveMainWorldGlobal = null;
    this._mainWorldContext = null;
    // Made on first use: it names Date, Array and JSON in the context's
    // global, which in the page's own world resolves them there.
    this._jsonStringifyObjectValue = null;
  }

  // Camoucat: options for code compiled into the page's own global (its
  // window with world isolation off, or a worker's global), whose frames the
  // page's principal can read. hideFromContent keeps them out of the page's
  // Error().stack and Function.caller. An isolated world's frames are not the
  // page's to read, so that code keeps its own stacks. The page names its
  // window's code after the document, as an inline <script> is, never the
  // default "debugger eval code". C++ tells this code apart by how it was
  // compiled, never by its name (JS::IsScriptedCallerDebuggerCode).
  _evalOptions(options) {
    if (!this._domWindow)
      return {...options, hideFromContent: true};
    if (this._contextGlobal !== this._domWindow)
      return options;
    return {...options, hideFromContent: true, url: this._domWindow.document.URL};
  }

  get _jsonStringifyObject() {
    if (this._jsonStringifyObjectValue)
      return this._jsonStringifyObjectValue;
    return this._jsonStringifyObjectValue = this._debuggee.executeInGlobal(`((stringify, object) => {
      const oldToJSON = Date.prototype?.toJSON;
      if (oldToJSON)
        Date.prototype.toJSON = undefined;
      const oldArrayToJSON = Array.prototype.toJSON;
      const oldArrayHadToJSON = Array.prototype.hasOwnProperty('toJSON');
      if (oldArrayHadToJSON)
        Array.prototype.toJSON = undefined;

      let hasSymbol = false;
      const result = stringify(object, (key, value) => {
        if (typeof value === 'symbol')
          hasSymbol = true;
        return value;
      });

      if (oldToJSON)
        Date.prototype.toJSON = oldToJSON;
      if (oldArrayHadToJSON)
        Array.prototype.toJSON = oldArrayToJSON;

      return hasSymbol ? undefined : result;
    }).bind(null, JSON.stringify.bind(JSON))`, this._evalOptions()).return;
  }

  id() {
    return this._id;
  }

  auxData() {
    return this._auxData;
  }

  _isIsolatedWorldContext() {
    return !!this._auxData.name;
  }

  // Camoucat: opt this world into the `mw:` escape hatch.
  //
  // The page's global arrives as a getter, not a value. Init scripts run from
  // _onGlobalObjectCleared(), and the global reachable at that moment is not
  // always the one the document settles on -- capturing it there sent main-world
  // init scripts into a global nothing ever read, which looked like a race
  // rather than a bug (#738). Reading it back on each use is what makes the
  // main world reliable for init scripts.
  enableMainWorld(resolveDomWindow) {
    this._resolveMainWorldGlobal = resolveDomWindow;
  }

  // Camoucat: the context `mw:` scripts run in, built on first use. Building it
  // lazily keeps the page's own global out of the debuggee set entirely for
  // sessions that never use `mw:`, even with the flag on.
  mainWorldContext() {
    if (!this._resolveMainWorldGlobal)
      return null;
    const domWindow = this._resolveMainWorldGlobal();
    if (!domWindow)
      return null;
    // Rebuild if the document swapped its global since the twin was built.
    // Evaluating into the superseded one throws or writes where nothing reads,
    // and evaluateScriptSafely() swallows both.
    if (this._mainWorldContext && this._mainWorldContext._contextGlobal !== domWindow) {
      this._runtime._destroyMainWorldContext(this._mainWorldContext);
      this._mainWorldContext = null;
    }
    if (!this._mainWorldContext) {
      this._mainWorldContext = new ExecutionContext(this._runtime, domWindow, domWindow, {
        frameId: this._auxData.frameId,
        name: '',
      });
    }
    return this._mainWorldContext;
  }

  // Camoucat: `page.evaluate(() => window.open(...))` has to keep working while
  // the popup blocker stays at Firefox's default, because a gesture-less
  // window.open() returning a window instead of null is a one-bit automation
  // tell any page can read (dom.disable_open_during_load).
  // nsIDocShell.driverPopupsAllowed lifts the blocker for
  // this docShell -- unlike upstream's setHandlingUserInput() it grants NO
  // user-gesture activation, so navigator.userActivation and the autoplay
  // policy are untouched.
  //
  // SYNCHRONOUS scope only, deliberately. Holding it across the promise an
  // async evaluate returns would leave the blocker open for as long as that
  // evaluate runs, and a page polling window.open() on a timer would eventually
  // land inside the window -- silent on stock, one popup on camoucat. So a
  // popup opened after an `await` inside the evaluated function is blocked,
  // exactly as it is on stock without an activation.
  withDriverPopups(fn) {
    const docShell = this._domWindow?.docShell;
    if (!docShell)
      return fn();
    // Counted, not a plain boolean: one docShell carries both the isolated and
    // the main world, and two evaluates can interleave, so the inner one must
    // not clear the flag out from under the outer one.
    driverPopupDepth.set(docShell, (driverPopupDepth.get(docShell) || 0) + 1);
    docShell.driverPopupsAllowed = true;
    try {
      return fn();
    } finally {
      const left = (driverPopupDepth.get(docShell) || 1) - 1;
      driverPopupDepth.set(docShell, left);
      if (!left)
        docShell.driverPopupsAllowed = false;
    }
  }

  async evaluateScript(script, exceptionDetails = {}) {
    // Camoucat: upstream Playwright runs every evaluate() as user input and
    // grants the document a user-gesture activation. Init scripts run through
    // this path at load, so every page saw navigator.userActivation.hasBeenActive
    // === true, autoplay "allowed" and popups permitted before any input -- a
    // stock Firefox grants activation only from real input, which juggler's
    // synthesized-trusted clicks already provide (measured 2026-09-14).
    let {success, obj} = this._getResult(
        this.withDriverPopups(() => this._debuggee.executeInGlobal(script, this._evalOptions())), exceptionDetails);
    if (!success)
      return null;
    if (obj && obj.isPromise) {
      const awaitResult = await this._runtime._awaitPromise(this, obj, exceptionDetails);
      if (!awaitResult.success)
        return null;
      obj = awaitResult.obj;
    }
    return this._createRemoteObject(obj);
  }

  evaluateScriptSafely(script) {
    try {
      this._debuggee.executeInGlobal(script, this._evalOptions());
    } catch (e) {
      dump(`WARNING: ${e.message}\n${e.stack}\n`);
    }
  }

  async evaluateFunction(functionText, args, exceptionDetails = {}) {
    const funEvaluation = this._getResult(this._debuggee.executeInGlobal('(' + functionText + ')', this._evalOptions()), exceptionDetails);
    if (!funEvaluation.success)
      return null;
    if (!funEvaluation.obj.callable)
      throw new Error('functionText does not evaluate to a function!');
    args = args.map(arg => {
      if (arg.objectId) {
        if (!this._remoteObjects.has(arg.objectId))
          throw new Error('Cannot find object with id = ' + arg.objectId);
        return this._remoteObjects.get(arg.objectId);
      }
      switch (arg.unserializableValue) {
        case 'Infinity': return Infinity;
        case '-Infinity': return -Infinity;
        case '-0': return -0;
        case 'NaN': return NaN;
        default: return this._toDebugger(arg.value);
      }
    });
    // Camoucat: no synthetic user activation here either (see evaluateScript).
    //
    // Called from Debugger-compiled code with bypassCSP, so the page's CSP
    // does not block an eval the call makes. Debugger.Object.apply does not
    // lift CSP, and lifting it there by clearing every JS security callback let
    // a page read the isolated world's and Juggler's frames in new Error().stack.
    const bindings = {fn: funEvaluation.obj};
    const names = args.map((arg, i) => {
      bindings['arg' + i] = arg;
      return 'arg' + i;
    });
    let {success, obj} = this._getResult(this.withDriverPopups(() => this._debuggee.executeInGlobalWithBindings(
        `fn(${names.join(', ')})`, bindings, this._evalOptions({useInnerBindings: true, bypassCSP: true}))), exceptionDetails);
    if (!success)
      return null;
    if (obj && obj.isPromise) {
      const awaitResult = await this._runtime._awaitPromise(this, obj, exceptionDetails);
      if (!awaitResult.success)
        return null;
      obj = awaitResult.obj;
    }
    return this._createRemoteObject(obj);
  }

  addBinding(name, script) {
    Cu.exportFunction((...args) => {
      emitEvent(this._runtime.events.onBindingCalled, {
        executionContextId: this._id,
        name,
        payload: args[0],
      });
    }, this._contextGlobal, {
      defineAs: name,
    });
    this.evaluateScriptSafely(script);
  }

  unsafeObject(objectId) {
    if (!this._remoteObjects.has(objectId))
      return;
    return { object: this._remoteObjects.get(objectId).unsafeDereference() };
  }

  rawValueToRemoteObject(rawValue) {
    const debuggerObj = this._debuggee.makeDebuggeeValue(rawValue);
    return this._createRemoteObject(debuggerObj);
  }

  // Camoucat: a result's subtype comes from its internal class, which Debugger
  // reads without running page code. Testing `instanceof page[ClassName]`
  // resolved the page's lazy standard classes from chrome, in an order no page
  // does: Object.getOwnPropertyNames(Uint8Array) then listed name before length,
  // and the globals moved, after any evaluate.
  static _SUBTYPES = new Map([
    ['RegExp', 'regexp'], ['Date', 'date'], ['Map', 'map'], ['Set', 'set'],
    ['WeakMap', 'weakmap'], ['WeakSet', 'weakset'], ['Error', 'error'], ['Promise', 'promise'],
    ...['Int8Array', 'Uint8Array', 'Uint8ClampedArray', 'Int16Array', 'Uint16Array', 'Int32Array',
        'Uint32Array', 'Float32Array', 'Float64Array'].map(name => [name, 'typedarray']),
  ]);

  _subtypeOfClass(debuggerObj) {
    let target = debuggerObj;
    try {
      target = debuggerObj.unwrap() || debuggerObj;
    } catch (e) {
    }
    return ExecutionContext._SUBTYPES.get(target.class);
  }

  _createRemoteObject(debuggerObj) {
    if (debuggerObj instanceof Debugger.Object) {
      const objectId = generateId();
      this._remoteObjects.set(objectId, debuggerObj);
      const rawObj = debuggerObj.unsafeDereference();
      const type = typeof rawObj;
      let subtype = undefined;
      if (debuggerObj.isProxy)
        subtype = 'proxy';
      else if (Array.isArray(rawObj))
        subtype = 'array';
      else if (Object.is(rawObj, null))
        subtype = 'null';
      else if (typeof Node !== 'undefined' && Node.isInstance(rawObj))
        subtype = 'node';
      else
        subtype = this._subtypeOfClass(debuggerObj);
      return {objectId, type, subtype};
    }
    if (typeof debuggerObj === 'symbol') {
      const objectId = generateId();
      this._remoteObjects.set(objectId, debuggerObj);
      return {objectId, type: 'symbol'};
    }

    let unserializableValue = undefined;
    if (Object.is(debuggerObj, NaN))
      unserializableValue = 'NaN';
    else if (Object.is(debuggerObj, -0))
      unserializableValue = '-0';
    else if (Object.is(debuggerObj, Infinity))
      unserializableValue = 'Infinity';
    else if (Object.is(debuggerObj, -Infinity))
      unserializableValue = '-Infinity';
    return unserializableValue ? {unserializableValue} : {value: debuggerObj};
  }

  // Camoucat: mainWorldEvaluate's result is plain data it built in the page
  // (objects, arrays, primitives). Read it through Debugger, not with the
  // page's JSON.stringify: the stringify wrapper named JSON, Date and Array in
  // the page, which resolved them there out of the page's own order, and
  // stringify looked up the page's toJSON on every object (the global-order regression).
  ensurePlainToValue(protocolObject) {
    if (!protocolObject.objectId)
      return protocolObject;
    const obj = this._remoteObjects.get(protocolObject.objectId);
    this._remoteObjects.delete(protocolObject.objectId);
    return {value: this._plainValue(obj)};
  }

  // What JSON.parse(JSON.stringify(value)) gives for plain data, read without
  // running page code: undefined members are left out, undefined items null.
  _plainValue(value) {
    if (!(value instanceof Debugger.Object))
      return value;
    const read = name => {
      const descriptor = value.getOwnPropertyDescriptor(name);
      return descriptor ? this._plainValue(descriptor.value) : undefined;
    };
    if (value.class === 'Array') {
      const result = [];
      for (let i = 0; i < read('length'); ++i) {
        const item = read(String(i));
        result.push(item === undefined ? null : item);
      }
      return result;
    }
    const result = {};
    for (const name of value.getOwnPropertyNames()) {
      const item = read(name);
      if (item !== undefined)
        result[name] = item;
    }
    return result;
  }

  ensureSerializedToValue(protocolObject) {
    if (!protocolObject.objectId)
      return protocolObject;
    const obj = this._remoteObjects.get(protocolObject.objectId);
    this._remoteObjects.delete(protocolObject.objectId);
    return {value: this._serialize(obj)};
  }

  _toDebugger(obj) {
    if (typeof obj !== 'object')
      return obj;
    if (obj === null)
      return obj;
    const properties = {};
    for (let [key, value] of Object.entries(obj)) {
      properties[key] = {
        configurable: true,
        writable: true,
        enumerable: true,
        value: this._toDebugger(value),
      };
    }
    const baseObject = Array.isArray(obj) ? '([])' : '({})';
    const debuggerObj = this._debuggee.executeInGlobal(baseObject, this._evalOptions()).return;
    debuggerObj.defineProperties(properties);
    return debuggerObj;
  }

  _serialize(obj) {
    const result = this._debuggee.executeInGlobalWithBindings('stringify(e)', {e: obj, stringify: this._jsonStringifyObject}, this._evalOptions({useInnerBindings: true}));
    if (result.throw)
      throw new Error('Object is not serializable');
    return result.return === undefined ? undefined : JSON.parse(result.return);
  }

  disposeObject(objectId) {
    this._remoteObjects.delete(objectId);
  }

  getObjectProperties(objectId) {
    if (!this._remoteObjects.has(objectId))
      throw new Error('Cannot find object with id = ' + arg.objectId);
    const result = [];
    for (let obj = this._remoteObjects.get(objectId); obj; obj = obj.proto) {
      for (const propertyName of obj.getOwnPropertyNames()) {
        const descriptor = obj.getOwnPropertyDescriptor(propertyName);
        if (!descriptor.enumerable)
          continue;
        result.push({
          name: propertyName,
          value: this._createRemoteObject(descriptor.value),
        });
      }
    }
    return result;
  }

  _getResult(completionValue, exceptionDetails = {}) {
    if (!completionValue)
      throw new Error('evaluation terminated');
    if (completionValue.throw) {
      const options = this._evalOptions({useInnerBindings: true});
      if (this._debuggee.executeInGlobalWithBindings('e instanceof Error', {e: completionValue.throw}, options).return) {
        exceptionDetails.text = this._debuggee.executeInGlobalWithBindings('e.message', {e: completionValue.throw}, options).return;
        exceptionDetails.stack = this._debuggee.executeInGlobalWithBindings('e.stack', {e: completionValue.throw}, options).return;
      } else {
        exceptionDetails.value = this._serialize(completionValue.throw);
      }
      return {success: false, obj: null};
    }
    return {success: true, obj: completionValue.return};
  }
}

const listenersSymbol = Symbol('listeners');

function createEvent() {
  const listeners = new Set();
  const subscribeFunction = listener => {
    listeners.add(listener);
    return () => listeners.delete(listener);
  }
  subscribeFunction[listenersSymbol] = listeners;
  return subscribeFunction;
}

function emitEvent(event, ...args) {
  let listeners = event[listenersSymbol];
  if (!listeners || !listeners.size)
    return;
  listeners = new Set(listeners);
  for (const listener of listeners)
    listener.call(null, ...args);
}

// Export Runtime to global.
globalThis.Runtime = Runtime;
