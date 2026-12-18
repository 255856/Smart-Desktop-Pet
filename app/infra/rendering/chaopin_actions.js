// 超频猫猫的独立动作图层。坐标为 1040 方窗、fit=.9 下的设计像素，原点在两肩之间。
window.ChaopinActions = (() => {
    "use strict";
    const cells = [
        "upper", ["forearm", "cuff"], "armband", "hold", "loose",
        "mitten", "cupEar", ["palm", "grip"], "chest", "shine",
        "latte", "steam", "bowl", "book", "page",
        "bell", "clapper", "plush", "wand", "fish",
    ];
    const armParts = ["Part127", "Part153", "Part154", "Part158", "Part70"];
    const mix = (a, b, t) => a + (b - a) * t;
    function ease(a, b, x) {
        const t = Math.max(0, Math.min(1, (x - a) / (b - a)));
        return t * t * (3 - 2 * t);
    }

    // 使用上一帧已经过物理计算的网格包围盒。直接读顶点，不拷贝整组数组。
    function center(core, index, unit) {
        const v = core.getDrawableVertices(index);
        let x0 = Infinity, x1 = -Infinity, y0 = Infinity, y1 = -Infinity;
        for (let i = 0; i < v.length; i += 2) {
            x0 = Math.min(x0, v[i]);
            x1 = Math.max(x1, v[i]);
            y0 = Math.min(y0, v[i+1]);
            y1 = Math.max(y1, v[i+1]);
        }
        return [(x0+x1)*unit/2, -(y0+y1)*unit/2];
    }

    // 两层共用一张图集，肘部在身体后方，前臂在身体前方。复用精灵，避免逐帧新建纹理。
    class Layer extends PIXI.Container {
        constructor(textures) {
            super();
            this.textures = textures;
            this.used = 0;
        }
        begin(model, unit, x, y) {
            this.used = 0;
            this.position.copyFrom(model.position);
            this.rotation = model.rotation;
            this.scale.set(unit * model.scale.x, unit * model.scale.y);
            this.pivot.set(-x, -y);
        }
        put(name, x, y, angle = 0, sx = 1, sy = sx, alpha = 1) {
            const sprite = this.children[this.used++] || this.addChild(new PIXI.Sprite());
            sprite.texture = this.textures[name];
            sprite.anchor.set(.5);
            sprite.position.set(x, y);
            sprite.rotation = angle;
            sprite.scale.set(sx / 1.5, sy / 1.5);
            sprite.alpha = alpha;
            sprite.visible = true;
        }
        finish() {
            for (let i = this.used; i < this.children.length; i++) this.children[i].visible = false;
        }
    }

    // 每只手给出目标腕点、手腕转角、肘点和手型。袖子分别沿上臂、小臂旋转和缩短。
    // side=-1 为画面左侧。收放时肘先向外打开，避免直线穿过胸前的物体。
    function arm(back, front, side, lift, pose, prop) {
        const sx = side * 46, sy = 8;
        const [wx, wy, angle, ex, ey, hand, paired] = pose;
        const bend = Math.sin(lift * Math.PI);
        const elbowX = mix(side*77, ex, lift) + side*(paired ? 30 : 12)*bend;
        const elbowY = mix(105, ey, lift);
        const upperAngle = Math.atan2(sx-elbowX, elbowY-sy);
        const length = Math.hypot(sx-elbowX, sy-elbowY);
        back.put("upper", mix(sx, elbowX, .43), mix(sy, elbowY, .43), upperAngle, -side, length/110);
        if (side === 1) {
            back.put("armband", mix(sx, elbowX, .63), mix(sy, elbowY, .63), upperAngle);
        }
        let x, y, wrist;
        if (paired) {
            // 双手在腰间接住道具，随即一起抬高；腕点随物体移动。
            const grasp = ease(0, .48, lift);
            x = mix(side*127, wx, grasp);
            y = mix(190, wy, grasp);
            const direction = Math.atan2(x-elbowX, elbowY-y);
            // 手腕先转向杯沿，再抬前臂，最大弯曲量约 55°。
            const turn = Math.atan2(Math.sin(angle-direction), Math.cos(angle-direction));
            wrist = direction + Math.max(-.96, Math.min(.96, turn))*grasp;
        } else {
            // 以肘为轴插值，避免腕点从肘上穿过导致袖子缩成一条线。
            const target = Math.atan2(wx-ex, ey-wy);
            const inward = hand === "chest" ? side*2*Math.PI : 0;
            const arc = mix(side*2.61, target+inward, lift);
            const reach = mix(99, Math.hypot(wx-ex, wy-ey), lift);
            x = elbowX + Math.sin(arc)*reach;
            y = elbowY - Math.cos(arc)*reach;
            wrist = arc + (angle-target)*lift;
        }
        const foreAngle = Math.atan2(x-elbowX, elbowY-y);
        const poseHand = lift < .28 ? "loose" : hand;
        if (prop && poseHand === "grip") {
            // 手柄横穿掌心 (0, -22)，由四指和拇指压住。摇动时整只手一起转。
            front.put("palm", x, y, wrist, -side, 1);
            prop(x+22*Math.sin(wrist), y-22*Math.cos(wrist), wrist);
        }
        front.put(poseHand, x, y, wrist, -side, 1);
        // 只拉伸袖身。图中 -32 处缝在腕后 14 像素，+68 处包过肘尖 24 像素。
        const foreLength = Math.max(58, Math.hypot(x-elbowX, y-elbowY));
        const stretch = (foreLength+24-14)/100;
        const offset = 14+32*stretch;
        front.put("forearm", x-offset*Math.sin(foreAngle), y+offset*Math.cos(foreAngle),
                  foreAngle, -side, stretch);
        front.put("cuff", x, y, foreAngle, -side, 1);
    }

    function compose(back, front, scene, t, lift, mouthX, mouthY, eyeX, eyeY) {
        let left, right, prop;
        const reveal = ease(.28, .54, lift);
        const sway = Math.sin(t * Math.PI * 2);
        const settle = 1-ease(.46, 1, lift);
        // 双手握住同一件物体，先绘物体，再把两侧指尖扣到物体边上。
        function hold(x, y, width, depth, elbow) {
            const ey = 102+(y-48)*.24;
            left = [x-width, y+depth, .46, x*.45-elbow, ey, "hold", true];
            right = [x+width, y+depth, -.46, x*.45+elbow, ey, "hold", true];
        }
        switch (scene) {
        case "low_energy": {
            const rub = Math.sin(8*Math.PI*t) * ease(.16, .32, t) * ease(.81, .65, t);
            left = [eyeX-14+rub*8, eyeY+39-5*rub, .38+.18*rub, -94, 54, "mitten"];
            right = [27, 83, -1.04, 88, 110, "chest"];
            break;
        }
        case "voice_wake": {
            const lean = Math.sin(4*Math.PI*t);
            left = [mouthX-66+5*lean, mouthY+14, -.22+.17*lean, -122, 48, "cupEar"];
            right = [33, 64, -.88, 100, 101, "chest"];
            break;
        }
        case "fed": {
            const sip = ease(.21, .45, t) * ease(.79, .59, t);
            const x = mix(0, mouthX, sip), y = mix(mix(68, mouthY+32, sip), 145, settle);
            front.put("steam", x+4*sway, y-63-12*t, .1*sway, 1, 1, reveal*(1-sip));
            front.put("latte", x, y, -.09*sip, 1, 1, reveal);
            hold(x, y, 48, 24, 97);
            break;
        }
        case "hungry": {
            const liftBowl = Math.cos(4*Math.PI*t);
            const y = mix(42 - 13*liftBowl, 145, settle);
            front.put("bowl", 0, y, .065*sway, 1, 1, reveal);
            hold(0, y, 65, 19, 110);
            break;
        }
        case "thinking": {
            const turn = ease(.32, .9, t);
            const y = mix(60+6*sway, 145, settle);
            front.put("page", 0, y-32, 0, Math.cos(Math.PI*turn),
                      1+Math.sin(Math.PI*turn)*.55, reveal);
            front.put("book", 0, y, 0, 1, 1, reveal);
            hold(0, y, 82, 21, 119);
            break;
        }
        case "cheerful": {
            const swing = Math.sin(10*Math.PI*t);
            const lag = Math.cos(10*Math.PI*t);
            prop = (x, y, wrist) => {
                const a = wrist+Math.PI/2;
                const bx = x-57*Math.sin(a), by = y+57*Math.cos(a);
                front.put("bell", bx, by, a, 1, 1, reveal);
                front.put("clapper", bx-24*Math.sin(a), by+24*Math.cos(a), a-.67*lag, 1, 1, reveal);
                front.put("shine", x-59, y-35, a*.3, 1+.22*swing, 1+.22*swing, ease(.85, 1, lift));
            };
            left = [-132+7*swing, 6*lag, -.32+.42*swing, -99, 91, "grip"];
            right = [117, 6+14*sway, .25+.35*sway, 99, 99, "loose"];
            break;
        }
        case "idle_lonely": {
            const wave = Math.sin(6*Math.PI*t);
            prop = (x, y, wrist) => {
                const a = wrist-Math.PI/2;
                front.put("wand", x, y, a, 1, 1, reveal);
                front.put("fish", x+91*Math.sin(a), y-91*Math.cos(a),
                          .06+.34*Math.cos(6*Math.PI*t), 1, 1, reveal);
            };
            left = [-103+6*wave, 72+12*sway, .21+.23*wave, -90, 148, "grip"];
            right = [39, 110, -1.31, 98, 121, "chest"];
            break;
        }
        case "sleeping": {
            const y = mix(71+4*sway, 135, settle);
            front.put("plush", -4, y, -.085+.036*sway, 1, 1, reveal);
            left = [-46, y+42, 1.16, -111, 104, "chest", true];
            right = [42, y+24, -1.12, 110, 105, "chest", true];
            break;
        }
        }
        arm(back, front, -1, lift, left, prop);
        arm(back, front, 1, lift, right);
    }

    async function create(app, model, setMask = () => {}) {
        const im = model.internalModel, core = im.coreModel;
        if (im.originalWidth !== 3500 || im.originalHeight !== 6000) return null;
        const ids = core.getDrawableIds();
        const markers = ["ArtMesh586", "ArtMesh255", "ArtMesh331"].map(id => ids.indexOf(id));
        const parts = armParts.map(id => core.getPartIndex(id));
        if (markers.includes(-1) || parts.some(i => i < 0 || i >= core.getPartCount())) return null;
        const image = new Image();
        image.src = "chaopin_actions.svg";
        await image.decode();
        if (image.naturalWidth !== 1680 || image.naturalHeight !== 1344) {
            throw new Error("动作图集尺寸不匹配");
        }
        // 小窗的袖口线条不足一个像素。让 WebGL 2 预先过滤缩小后的图集，
        // WebGL 1 对非二次幂纹理只使用线性采样。每格的留白隔开相邻图案。
        const base = PIXI.BaseTexture.from(image, {
            scaleMode: PIXI.SCALE_MODES.LINEAR,
            mipmap: app.renderer.context.webGLVersion >= 2 ? PIXI.MIPMAP_MODES.ON : PIXI.MIPMAP_MODES.OFF,
        });
        const textures = {};
        // 窄分件在原格内左右排开，不扩大整张纹理。
        cells.forEach((cell, i) => {
            const names = Array.isArray(cell) ? cell : [cell];
            const width = 336 / names.length;
            names.forEach((key, j) => {
                textures[key] = new PIXI.Texture(base,
                    new PIXI.Rectangle((i%5)*336+j*width, Math.floor(i/5)*336, width, 336));
            });
        });
        const back = new Layer(textures), front = new Layer(textures);
        const unit = im.originalHeight / 936;
        const anchor = i => center(core, markers[i], im.pixelsPerUnit / unit);
        let motion = null, saved = [], settled = false;
        function stop() {
            if (!motion) return;
            app.ticker.remove(draw);
            app.stage.removeChild(back, front);
            parts.forEach((id, i) => core.setPartOpacityByIndex(id, saved[i]));
            motion = null;
            setMask("");
        }
        function draw() {
            try {
                // 在遍历舞台前撤下图层。Cubism 的 beforeModelUpdate 位于遍历中，
                // 此时删除兄弟节点会让 Pixi 在结束帧访问不存在的子节点。
                motion.frameTime = performance.now();
                const elapsed = Math.max(0, motion.frameTime - motion.start);
                if (!motion.persistent && elapsed >= motion.duration) {
                    stop();
                    return;
                }
                const progress = elapsed / motion.duration;
                const t = motion.loop ? progress % 1 : Math.min(progress, 1);
                const rise = ease(0, Math.min(440, motion.duration*.23), elapsed);
                const fall = motion.persistent ? 1 :
                    ease(0, Math.min(410, motion.duration*.21), motion.duration-elapsed);
                if (motion.persistent && !settled && rise === 1) {
                    settled = true;
                    setMask(motion.scene);
                }
                const [x, y] = anchor(0), [mx, my] = anchor(1), [ex, ey] = anchor(2);
                if (![x, y, mx, my, ex, ey].every(Number.isFinite)) throw new Error("锚点不可用");
                back.begin(model, unit, x, y);
                front.begin(model, unit, x, y);
                compose(back, front, motion.scene, t, rise*fall, mx-x, my-y, ex-x, ey-y);
                back.finish();
                front.finish();
                for (const id of parts) core.setPartOpacityByIndex(id, 0);
            } catch (error) {
                delete motion.frameTime;
                stop();
                console.warn("恢复原模型手臂", error);
            }
        }
        return {
            start(next) {
                stop();
                saved = parts.map(id => core.getPartOpacityByIndex(id));
                motion = next;
                settled = false;
                setMask("moving");
                app.stage.addChildAt(back, app.stage.getChildIndex(model));
                app.stage.addChild(front);
                // 与应用使用同一个时钟，在 Pixi 绘制之前取样。收起时完全移除回调。
                app.ticker.add(draw);
                return true;
            },
            stop,
            destroy() {
                stop();
                back.destroy({children: true});
                front.destroy({children: true});
                for (const texture of Object.values(textures)) texture.destroy();
                base.destroy();
            },
        };
    }
    return {create};
})();
