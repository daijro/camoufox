"use strict";

const { initialize } = ChromeUtils.importESModule('resource://gre/modules/juggler/content/main.js');

const Ci = Components.interfaces;

let sameProcessInstanceNumber = 0;

// One set of agents per local root: the topmost frame of each part of a page
// that lives in this process. A page's top frame is one; so is every cross-site
// iframe, which Firefox gives a process of its own. Its frames in this process
// are followed by the same agents, up to the next frame that is elsewhere.
const localRootToAgents = new Map();

function localRoot(browsingContext) {
  while (browsingContext.parent && browsingContext.parentWindowContext?.isInProcess)
    browsingContext = browsingContext.parent;
  return browsingContext;
}

// A page entering the bfcache keeps its window, so its actors stay: it is the
// agents that let go of the driver, and take it back up when the page returns.
// Observer topics, not pagehide and pageshow, for the reason in
// components/Juggler.js.
function agentsForDocument(document) {
  const browsingContext = document.defaultView?.browsingContext;
  return browsingContext && localRootToAgents.get(browsingContext);
}

Services.obs.addObserver(document => {
  const agents = agentsForDocument(document);
  if (!agents)
    return;
  agents.hiddenDocument = document;
  // BrowsingContext::DeactivateDocuments marks the page as cached only after
  // it has hidden every document.
  Services.tm.dispatchToMainThread(() => {
    if (agents.hiddenDocument === document && agentsForDocument(document) === agents &&
        document.defaultView.browsingContext.isInBFCache && !agents.frozen)
      agents.freeze();
  });
}, 'content-page-hidden');

// A document that is shown again after it was hidden comes from the bfcache;
// every other one is new.
Services.obs.addObserver(document => {
  const agents = agentsForDocument(document);
  if (!agents)
    return;
  const returns = agents.hiddenDocument === document;
  agents.hiddenDocument = null;
  if (!returns)
    return;
  if (!agents.frozen)
    agents.freeze();
  agents.thaw();
  agents.channel.bindToActor(agents.actor);
  // The browser side bound another page's actor meanwhile.
  agents.actor.sendAsyncMessage('juggler:thawed');
}, 'content-page-shown');

export class JugglerFrameChild extends JSWindowActorChild {
  constructor() {
    super();
  }

  handleEvent(aEvent) {
    const agents = localRootToAgents.get(localRoot(this.browsingContext));
    if (!agents)
      return;
    if (aEvent.type === 'DOMWillOpenModalDialog') {
      agents.channel.pause();
      return;
    }
    if (aEvent.type === 'DOMModalDialogClosed') {
      agents.channel.resumeSoon();
      return;
    }
  }

  actorCreated() {
    this.actorName = `content::${this.browsingContext.browserId}/${this.browsingContext.id}/${++sameProcessInstanceNumber}`;

    if (this.document.documentURI.startsWith('moz-extension://'))
      return;

    // The agents of the local root follow the frames below it.
    if (!this.manager.isProcessRoot)
      return;

    let agents = localRootToAgents.get(this.browsingContext);
    if (!agents) {
      agents = initialize(this.browsingContext, this.docShell);
      localRootToAgents.set(this.browsingContext, agents);
    }
    agents.channel.bindToActor(this);
    agents.actor = this;
  }

  didDestroy() {
    const agents = localRootToAgents.get(this.browsingContext);
    if (!agents) {
      // A frame whose next document belongs to another process leaves this one.
      localRootToAgents.get(localRoot(this.browsingContext))?.frameTree.onFrameWindowDestroyed(this.browsingContext);
      return;
    }
    // The agents are already re-bound to a new actor.
    if (agents.actor !== this)
      return;

    localRootToAgents.delete(this.browsingContext);

    agents.channel.resetTransport();
    agents.pageAgent.dispose();
    agents.frameTree.dispose();
  }

  // The observer topic only creates the actor (components/Juggler.js).
  observe() { }

  receiveMessage() { }
}
