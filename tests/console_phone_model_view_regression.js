'use strict';
const assert=require('assert'),fs=require('fs'),vm=require('vm');
const assetRoot=process.argv[2]||'app/foundation/console';
const classicRoot=fs.existsSync(assetRoot+'/classic/phone-model.js')?assetRoot+'/classic':assetRoot;
const source=fs.readFileSync(classicRoot+'/phone-model.js','utf8');
const start=source.indexOf('  const bounded='),end=source.indexOf('    update(simulator',start);
assert(start>=0&&end>start,'exercise the actual optional view methods');
const root={rotation:{x:-.035,y:-.12}},camera={zoom:1,updates:0,updateProjectionMatrix(){this.updates++;}};
const api=vm.runInNewContext(`(()=>{${source.slice(start,end)}};})()`,{root,camera});
assert.strictEqual(root.rotation.x,-.035,'creating the API leaves the connected phone view intact');
assert.strictEqual(camera.updates,0);
api.setView({rotationX:.2,rotationY:-.3,zoom:1.2});
assert.strictEqual(root.rotation.x,-.035+.2);assert.strictEqual(root.rotation.y,-.12-.3);assert.strictEqual(camera.zoom,1.2);
api.setView({rotationX:100,rotationY:-100,zoom:100});
assert.strictEqual(root.rotation.x,-.035+.65);assert.strictEqual(root.rotation.y,-.12-1.2);assert.strictEqual(camera.zoom,1.6);
api.setView({rotationX:-100,rotationY:100,zoom:-100});
assert.strictEqual(root.rotation.x,-.035-.65);assert.strictEqual(root.rotation.y,-.12+1.2);assert.strictEqual(camera.zoom,.7);
for(const bad of [NaN,Infinity,-Infinity,'1',null]) {
 api.setView({rotationX:bad,rotationY:bad,zoom:bad});
 assert.strictEqual(root.rotation.x,-.035);assert.strictEqual(root.rotation.y,-.12);assert.strictEqual(camera.zoom,1);
}
api.setView({rotationX:.3,rotationY:.5,zoom:1.4});api.resetView();
assert.strictEqual(root.rotation.x,-.035);assert.strictEqual(root.rotation.y,-.12);assert.strictEqual(camera.zoom,1);
assert.strictEqual(camera.updates,10,'every view change refreshes the projection');
console.log('phone model view: unchanged default, finite bounded rotation/zoom and exact reset passed');
