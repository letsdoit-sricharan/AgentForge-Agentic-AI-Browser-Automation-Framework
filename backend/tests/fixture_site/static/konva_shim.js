// Minimal stand-in for the parts of Konva the plugin reads:
// Konva.stages[0].getLayers(), stage.find('Rect'), node.getAttr / setAttr /
// id() / fire(). It also draws the seats on a real <canvas> so screenshots
// show something. Written for the fixture site; loads nothing from outside.
(function () {
  "use strict";

  class Node {
    constructor(attrs) {
      this.attrs = Object.assign({}, attrs || {});
      this.handlers = {};
    }
    getAttr(key) { return this.attrs[key]; }
    setAttr(key, value) { this.attrs[key] = value; return this; }
    id() { return this.attrs.id || ""; }
    on(type, fn) { (this.handlers[type] = this.handlers[type] || []).push(fn); return this; }
    fire(type, evt) {
      const event = Object.assign({ type: type, target: this }, evt || {});
      (this.handlers[type] || []).forEach((fn) => fn.call(this, event));
      return this;
    }
  }

  class Rect extends Node {}

  class Layer extends Node {
    constructor(attrs) { super(attrs); this.children = []; }
    add(node) { this.children.push(node); return this; }
  }

  class Stage extends Node {
    constructor(attrs) {
      super(attrs);
      this.layers = [];
      const container = typeof attrs.container === "string"
        ? document.getElementById(attrs.container) : attrs.container;
      this.canvas = document.createElement("canvas");
      this.canvas.width = attrs.width;
      this.canvas.height = attrs.height;
      container.appendChild(this.canvas);
      Konva.stages.push(this);
    }
    add(layer) { this.layers.push(layer); return this; }
    getLayers() { return this.layers.slice(); }
    find(selector) {
      if (selector !== "Rect") return [];
      const found = [];
      this.layers.forEach((layer) => layer.children.forEach((n) => { if (n instanceof Rect) found.push(n); }));
      return found;
    }
    draw() {
      const ctx = this.canvas.getContext("2d");
      ctx.clearRect(0, 0, this.canvas.width, this.canvas.height);
      this.find("Rect").forEach((n) => {
        const a = n.attrs;
        ctx.fillStyle = a.fill || "#FFFFFF";
        ctx.strokeStyle = a.stroke || "#1EA83C";
        ctx.fillRect(a.x, a.y, a.width, a.height);
        ctx.strokeRect(a.x, a.y, a.width, a.height);
      });
      return this;
    }
  }

  window.Konva = { stages: [], Stage: Stage, Layer: Layer, Rect: Rect };
})();
