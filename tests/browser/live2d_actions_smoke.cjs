// Offline test of the real bridge and artwork timeline without the paid model or a GPU.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const source = file => fs.readFileSync(path.join(__dirname, "../../app/infra/rendering", file), "utf8");
const svg = source("chaopin_actions.svg");
const sprites = [...svg.matchAll(/<g id="(\w+)" transform="translate\((\d+) (\d+)\)"/g)];
assert.equal(sprites.length, 20);
sprites.forEach(([, name, x, y], i) => {
    assert.equal(Number(x), 112 + i%5*224, name);
    assert.equal(Number(y), 112 + Math.floor(i/5)*224, name);
});

class Point {
    set(x, y = x) { this.x = x; this.y = y; }
    copyFrom(other) { this.set(other.x, other.y); }
}
let rendering = false;
class Container {
    position = new Point();
    scale = new Point();
    pivot = new Point();
    anchor = new Point();
    children = [];
    addChild(child) { this.children.push(child); return child; }
    addChildAt(child, i) { this.children.splice(i, 0, child); }
    getChildIndex(child) { return this.children.indexOf(child); }
    removeChild(...nodes) {
        assert.equal(rendering, false, "do not remove siblings while Pixi is rendering");
        this.children = this.children.filter(child => !nodes.includes(child));
    }
    destroy() { this.children.length = 0; }
}
const PIXI = {
    SCALE_MODES: {LINEAR: 1}, MIPMAP_MODES: {ON: 2, OFF: 0},
    Container, Sprite: Container, BaseTexture: {from: () => ({destroy() {}})},
    Rectangle: class { constructor(x, y) { this.index = x/336 + y/336*5; } },
    Texture: class {
        constructor(base, frame) { this.name = sprites[frame.index][1]; }
        destroy() {}
    },
};
const tick = new Set();
const app = {stage: new Container(), renderer: {context: {webGLVersion: 2}},
             ticker: {add: fn => tick.add(fn), remove: fn => tick.delete(fn)}};
const parts = ["Part127", "Part153", "Part154", "Part158", "Part70"];
const saved = [1, 1, .7, .8, 1], opacity = saved.slice();
const params = {};
const core = {
    getDrawableIds: () => ["ArtMesh586", "ArtMesh255", "ArtMesh331"],
    getDrawableVertices: id => [0, id*.08, .01, id*.08+.01],
    getPartIndex: id => parts.indexOf(id),
    getPartCount: () => parts.length,
    getPartOpacityByIndex: i => opacity[i],
    setPartOpacityByIndex: (i, value) => { opacity[i] = value; },
    setParameterValueById: (key, value) => { params[key] = value; },
};
const model = app.stage.addChild(new Container());
model.position.set(520);
model.scale.set(.156);
model.rotation = .02;
model.internalModel = {coreModel: core, originalWidth: 3500, originalHeight: 6000, pixelsPerUnit: 3500};
let now = 0;
const context = vm.createContext({
    window: {addEventListener() {}}, performance: {now: () => now}, PIXI, console,
    Image: class { naturalWidth = 1680; naturalHeight = 1344; async decode() {} },
});
vm.runInContext(source("chaopin_actions.js"), context);
vm.runInContext([...source("live2d_bridge.html").matchAll(/<script>([\s\S]*?)<\/script>/g)].at(-1)[1], context);
const pet = context.window.live2d;
pet.model = model;
const motion = {duration: 2000, illustrated: true, params: {}, curves: {}, fallback: {legacy: 1}};
function frame(dt) {
    now += dt;
    tick.forEach(fn => fn());
    rendering = true;
    pet._applyStateMotion(core, now+2);
    rendering = false;
}
function restored() {
    assert.deepEqual(opacity, saved);
    assert.deepEqual(app.stage.children, [model]);
    assert.equal(tick.size, 0);
}
async function run() {
    const create = context.window.ChaopinActions.create;
    assert.equal(await create(app, {internalModel: {originalWidth: 512}}), null);
    pet.playStateMotion({...motion, scene: "fed"});
    frame(500);
    assert.equal(params.legacy, 1);
    pet.stopStateMotion();
    delete params.legacy;
    const masks = [];
    pet._actions = await create(app, model, state => masks.push(state));
    const expected = {low_energy: "mitten", hungry: "bowl", fed: "latte", voice_wake: "cupEar",
                      thinking: "book", cheerful: "bell", idle_lonely: "wand", sleeping: "plush"};
    for (const [scene, prop] of Object.entries(expected)) {
        pet.playStateMotion({...motion, scene});
        for (let i = 0; i < 40; i++) {
            frame(i === 0 ? 49 : 50);
            assert.equal(tick.size, 1);
            assert.deepEqual(opacity, [0, 0, 0, 0, 0]);
            const [back, body, front] = app.stage.children;
            assert.equal(body, model);
            assert.equal(front.rotation, model.rotation);
            assert.equal(back.children.filter(s => s.visible && s.texture.name === "upper").length, 2);
            const visible = front.children.filter(s => s.visible);
            const arms = visible.filter(s => s.texture.name === "forearm");
            assert.equal(arms.length, 2);
            assert(arms.every(s => s.scale.y > .35), "avoid a collapsed sleeve");
            if (i === 18) assert(visible.some(s => s.texture.name === prop && s.alpha > 0), scene);
        }
        frame(2);
        restored();
        assert.deepEqual(masks.splice(0), ["moving", ""]);
    }
    assert.equal(params.legacy, undefined);
    pet.playStateMotion({...motion, scene: "sleeping", loop: true, persistent: true});
    frame(6000);
    model.scale.set(.0312);
    frame(100);
    assert(Math.abs(app.stage.children[2].scale.x - .2) < 1e-6);
    pet.playStateMotion({...motion, scene: "fed"});
    frame(180);
    pet.stopStateMotion();
    restored();
    assert.deepEqual(masks, ["moving", "sleeping", "", "moving", ""]);
    pet._actions.destroy();
}
run().catch(error => { console.error(error); process.exitCode = 1; });
