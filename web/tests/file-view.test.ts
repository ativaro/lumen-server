import assert from 'node:assert/strict';
import test from 'node:test';
import {viewKind} from '../src/file-view.ts';
test('Reader recognizes supported raster sources without treating SVG as a bitmap',()=>{
 for(const [name,mime] of [['photo.HEIC','application/octet-stream'],['photo.heif','image/heif'],['photo.avif','image/avif'],['photo.tiff','image/tiff'],['photo.jxl','image/jxl'],['photo.png','image/png']])assert.equal(viewKind({name,mime}),'image');
 assert.equal(viewKind({name:'drawing.svg',mime:'image/svg+xml'}),'text');
});
