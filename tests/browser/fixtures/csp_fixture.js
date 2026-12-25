/* The Vue Flow features the flow editor uses (see prototypes/flow-editor-vue), without a server:
   a render-function node with handles, drag with snapping, draw, reroute, pan, zoom, fit view. */
'use strict';
(() => {
  const { createApp, h, nextTick } = Vue;
  const { VueFlow, Handle, Position, useVueFlow } = VueFlowCore;
  const byId = (id) => document.getElementById(id);
  // Bug in @vue-flow/core 1.48.2's browser build: it reads an undeclared global.
  window.production ??= 'production';
  const graph = JSON.parse(byId('graph').textContent);

  const Step = {
    props: ['id', 'data'],
    setup: (props) => () => [
      h(Handle, { id: 'in', type: 'target', position: Position.Top, class: 'cover', connectableStart: false }),
      h('div', { class: 'step-title' }, props.data.title),
      h('div', { class: 'step-text' }, props.data.text),
      props.data.buttons.map((b) => h('div', { key: b.id, class: 'step-button' }, [
        h('span', b.label),
        h(Handle, { id: b.id, type: 'source', position: Position.Right, isValidConnection: (c) => c.source !== c.target }),
      ])),
    ],
  };

  let flow;
  function report() {
    byId('state').textContent = JSON.stringify({
      nodes: Object.fromEntries(flow.getNodes.value.map((n) => [n.id, [n.position.x, n.position.y]])),
      edges: flow.getEdges.value.map((e) => `${e.source}.${e.sourceHandle}>${e.target}`).sort(),
      zoom: flow.viewport.value.zoom,
    });
  }

  createApp({
    setup() {
      flow = useVueFlow();
      flow.onConnect((c) => {
        flow.addEdges([{ ...c, id: `${c.source}-${c.sourceHandle}`, type: 'smoothstep', updatable: 'target' }]);
        nextTick(report);
      });
      flow.onEdgeUpdate(({ edge, connection }) => { flow.updateEdge(edge, connection); nextTick(report); });
      flow.onNodeDragStop(() => nextTick(report));
      flow.onViewportChangeEnd(() => report());
      flow.onNodesInitialized(() => {
        flow.setViewport({ x: 0, y: 0, zoom: 1 });
        nextTick(report);
      });
      nextTick(() => { flow.setNodes(graph.nodes); flow.setEdges(graph.edges); });
      return () => {
        const { x, y, zoom } = flow.viewport.value;
        return h(VueFlow, {
          snapToGrid: true,
          snapGrid: [20, 20],
          nodeDragThreshold: 0,
          connectionMode: 'strict',
          connectionRadius: 30,
          deleteKeyCode: null,
          minZoom: 0.3,
          maxZoom: 2,
          // A style object, as the editor uses for its grid.
          style: { backgroundSize: `${20 * zoom}px ${20 * zoom}px`, backgroundPosition: `${x}px ${y}px` },
        }, { 'node-step': (props) => h(Step, props) });
      };
    },
  }).mount('#canvas');

  byId('fit').addEventListener('click', () => flow.fitView({ padding: 0.3, duration: 100 }).then(report));
})();
