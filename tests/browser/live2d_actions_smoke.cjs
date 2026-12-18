// Offline test of the real bridge and artwork timeline without the paid model or a GPU.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const source = file => fs.readFileSync(path.join(__dirname, "../../app/infra/rendering", file), "utf8");
const svg = source("chaopin_actions.svg");
const sprites = [...svg.matchAll(/<g id="(\w+)" transform="translate\((\d+) (\d+)\)"/g)];
assert.equal(sprites.length, 22);
const byCenter = new Map(sprites.map(([, name, x, y]) => [x + "," + y, name]));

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
    Rectangle: class {
        constructor(x, y, w, h) {
            this.name = byCenter.get([(x+w/2)/1.5, (y+h/2)/1.5].join(","));
            assert(this.name, "texture center must match an SVG part");
            assert.equal(w, ["forearm", "cuff", "palm", "grip"].includes(this.name) ? 168 : 336);
            assert.equal(h, 336);
        }
    },
    Texture: class {
        constructor(base, frame) { this.name = frame.name; }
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
function checkArms(visible, prop) {
    const named = name => visible.filter(s => s.texture.name === name);
    const arms = named("forearm"), cuffs = named("cuff");
    assert.equal(arms.length, 2);
    assert.equal(cuffs.length, 2);
    arms.forEach((arm, i) => {
        const cuff = cuffs[i];
        assert(arm.scale.y > .35, "avoid a collapsed sleeve");
        assert.equal(cuff.scale.x, arm.scale.x);
        assert.equal(cuff.scale.y, 1/1.5);
        assert.equal(cuff.rotation, arm.rotation);
        const dx = arm.position.x-cuff.position.x, dy = arm.position.y-cuff.position.y;
        const seam = 32*arm.scale.y*1.5;
        assert(Math.abs(dx+(14+seam)*Math.sin(arm.rotation)) < 1e-6);
        assert(Math.abs(dy-(14+seam)*Math.cos(arm.rotation)) < 1e-6);
    });
    const [palm] = named("palm"), [grip] = named("grip");
    assert.equal(!!palm, !!grip);
    if (!grip) {
        assert.equal(named("bell").length + named("wand").length, 0);
        return;
    }
    const [handle] = named(prop);
    assert(visible.indexOf(palm) < visible.indexOf(handle));
    assert(visible.indexOf(handle) < visible.indexOf(grip));
    assert.deepEqual(palm.position, grip.position);
    assert.equal(palm.rotation, grip.rotation);
    assert.deepEqual(grip.position, cuffs[0].position);
    const a = grip.rotation;
    assert(Math.abs(handle.rotation-a-(prop === "bell" ? 1 : -1)*Math.PI/2) < 1e-6);
    const length = prop === "bell" ? 57 : 0;
    const x = handle.position.x+length*Math.sin(handle.rotation);
    const y = handle.position.y-length*Math.cos(handle.rotation);
    assert(Math.abs(x-grip.position.x-22*Math.sin(a)) < 1e-6);
    assert(Math.abs(y-grip.position.y+22*Math.cos(a)) < 1e-6);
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
            checkArms(visible, prop);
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
