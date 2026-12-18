// Offline bridge checks; no renderer, real model, assets, or network required.
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const assert = require('node:assert/strict');
const html = fs.readFileSync(path.join(__dirname, '../../app/infra/rendering/live2d_bridge.html'), 'utf8');
const code = [...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].at(-1)[1];
let now = 1000;
function bridge() {
  const context = {window: {addEventListener() {}}, console: {log() {}, warn() {}}, performance: {now: () => now}};
  vm.createContext(context);
  vm.runInContext(code, context);
  const pet = context.window.live2d;
  const values = {};
  pet.model = {internalModel: {coreModel: {setParameterValueById: (id, value) => values[id] = value}}, focus() {}};
  pet.setTrackParams([{id: 'AngleX', gain: 30, axis: 'x'}, {id: 'AngleY', gain: 30, axis: 'y', sign: -1}], []);
  return {pet, values};
}
function run(fps) {
  now = 1000;
  const {pet, values} = bridge();
  pet.focus(1, 0.5);
  pet._write_track_params();
  assert(values.ParamEyeBallX > values.AngleX/30, 'eyes should lead the head');
  assert(values.AngleY < 0, 'preserve model-specific pitch direction');
  let previous = values.AngleX;
  for (let i = 0; i < fps; i++) {
    now += 1000/fps;
    pet._write_track_params();
    assert(values.AngleX >= previous-1e-8 && values.AngleX <= 30.00001, 'no overshoot');
    previous = values.AngleX;
  }
  assert(Math.abs(values.AngleX-30) < 0.03, 'head should settle');
  assert(values.ParamEyeBallX <= 1.00001, 'default eye gain must be 1');
  return values.AngleX;
}
assert(Math.max(...[12,30,60].map(run))-Math.min(...[12,30,60].map(run)) < 0.001, 'frame-rate-independent smoothing');
now = 1000;
const {pet, values} = bridge();
pet.setPose(0.5,0,300);
pet._write_track_params();
assert(values.AngleX > 0 && values.AngleX < 2, 'pose entry must ease in');
now += 300;
pet._write_track_params();
const before = values.AngleX;
now += 33;
pet._write_track_params();
assert(values.AngleX > 0 && Math.abs(values.AngleX-before) < 4, 'pose expiry must ease out');
pet.playPoseAnim('shake',1000);
const start = now;
now += 1;
pet._write_track_params();
assert(pet._poseAnim.start === start, 'gesture phase must start at invocation');
console.log('Live2D tracking checks passed: eye lead, signs, bounds, 12/30/60 fps, pose transitions and gesture phase.');

// A state action changes only the sampled frame. A replacement has no stale timer.
const frame = {};
const core = {setParameterValueById: (id, value, weight) => frame[id] = [value, weight]};
const motion = {duration: 2000, params: {gesture: 1}, curves: {tilt: [[0,0],[0.5,12],[1,0]]}};
pet.playStateMotion(motion);
pet._applyStateMotion(core, now+90);
assert.equal(frame.gesture[1], 0.5);
pet._applyStateMotion(core, now+1000);
assert.deepEqual(frame.tilt, [12,1]);
pet._applyStateMotion(core, now+2001);
assert.equal(pet._stateMotion, null);
pet.playStateMotion({...motion, persistent: true, loop: true, curves: {ParamEyeLOpen: [[0,0]]}});
pet._applyStateMotion(core, now+6400);
assert.deepEqual(frame.ParamEyeLOpen, [0,1]);
pet.stopStateMotion();
assert.equal(pet._stateMotion, null);
assert.equal(pet._keptParams?.gesture, undefined);

// A missing semantic binding must not select an arbitrary hairstyle or accessory.
const demoSource = fs.readFileSync(path.join(__dirname, '../../docs/demo/live2d-demo.js'), 'utf8');
const expressionCalls = [];
const demoContext = {window: {demo: {
  model: {internalModel: {settings: {expressions: [{Name: 'shy'}, {Name: '发型 双马尾'}]}}},
  setExpression: name => expressionCalls.push(name), _emitEmotion() {},
}}};
vm.createContext(demoContext);
vm.runInContext(demoSource.match(/function applyEmotion\(em\) \{[\s\S]*?^\}/m)[0], demoContext);
assert.match(demoContext.applyEmotion('love'), /已切换/);
assert.deepEqual(expressionCalls, ['shy']);
assert.match(demoContext.applyEmotion('scared'), /未绑定/);
assert.deepEqual(expressionCalls, ['shy'], 'unsupported emotions must preserve appearance');
console.log('Demo emotion checks passed: semantic alias and no random fallback.');
