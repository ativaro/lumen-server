import {Editor} from '@tiptap/core';
import {NoteRichDocument,noteExtensions} from '../src/note-rich-document';
export function checkRichDocument() {
 const editor=new Editor({extensions:noteExtensions()});
 const codec=new NoteRichDocument(editor.markdown!, 'Preserved', json=>editor.schema.nodeFromJSON(json).toJSON());
 let checks=0;
 function assert(ok:boolean,label:string){if(!ok)throw Error(label);checks++;}
 const samples=[
 ['# Titel\n\n**fett** und *kursiv*\n\n- eins\n- zwei\n',0],
 ['---\r\ntags: [Test]\r\ncustom: behalten\r\n---\r\n\r\nHallo Welt\r\n',0],
 ['- [ ] Offen\n- [x] Erledigt\n',0],
 ['| Name | Wert |\n| :--- | ---: |\n| Eins | Zwei |\n',0],
 ['[A](https://example.test) [[B|Alias]] und [C](https://example.org)\n',0],
 ['<u>Unterstrichen</u> und normal\n',0],
 ['Text[^1]\n\n[^1]: Fußnote\n',2],
 ['[Alias][id]\n\n[id]: https://example.test "Titel"\n',2],
 ['<script>alert(1)</script>\n',1],['<p><img src="https://example.test/tracker.png"></p>\n',1],['![[Zeichnung]]\n',1],
 ['```js\nconst a = 1;\n```\n',0],['Ein Absatz ^block-id\n',1],['%% Kommentar %%\n',1],
 ['![Bild](https://example.test/tracker.png)\n',1],['',0]
 ] as const;
 for(const [source,count] of samples){
  const doc=codec.load(source);
  assert(codec.save(doc)===source,`Unchanged: ${source}`);
  assert(doc.content!.filter(n=>n.type==='noteProtected').length===count,`Schema: ${source} => ${JSON.stringify(doc)}`);
  const modified=structuredClone(doc);modified.content!.push({type:'paragraph',content:[{type:'text',text:'Zusatz'}]});
  const result=codec.save(modified);
  assert(result.includes(source.trim())||!source.trim(),`Preservation: ${source} => ${result}`);
  assert(result.includes('Zusatz'),'New paragraph saved');
  const reloaded=codec.load(result);
  assert(reloaded.content!.at(-1)?.type==='paragraph'&&reloaded.content!.at(-1)?.content?.[0]?.text==='Zusatz', 'Appended paragraph must remain separate and editable: '+result);
 }
 const source='---\ntags: [Alt]\n---\n# Titel\n\nUnberührt **bleibt** exakt.\n\n[Alias][id]\n\n[id]: https://example.test\n';
 const doc=structuredClone(codec.load(source));doc.content![0].content![0].text='Neu';
 assert(codec.save(doc)===source.replace('# Titel','# Neu'),'Only changed heading differs');
 codec.header='---\ntags: [Neu]\n---\n';assert(codec.save(doc).startsWith(codec.header),'Tags survive body edits');
 function paragraphTexts(document: ReturnType<NoteRichDocument['load']>) {
  return document.content!.map(node => node.type === 'paragraph'
   ? (node.content ?? []).map(child => child.text ?? '').join('') : `[${node.type}]`);
 }
 for(const newline of ['\n','\r\n']) for(let empty=0;empty<=5;empty++) {
  const label=`${newline==='\n'?'LF':'CRLF'}, ${empty} empty paragraphs`;
  const source=`test${newline.repeat(2*(empty+1))}test1`;
  const expected=['test',...Array<string>(empty).fill(''),'test1'];
  let loaded=codec.load(source);
  assert(JSON.stringify(paragraphTexts(loaded))===JSON.stringify(expected),`Imported spacing: ${label}`);
  for(let cycle=0;cycle<3;cycle++) {
   const saved=codec.save(loaded);
   assert(saved===source,`Unchanged spacing remains exact after reload ${cycle}: ${label}`);
   loaded=codec.load(saved);
   assert(JSON.stringify(paragraphTexts(loaded))===JSON.stringify(expected),`Reload keeps empty paragraphs ${cycle}: ${label}`);
  }
  const edited=structuredClone(loaded);edited.content![0].content![0].text='changed';
  const saved=codec.save(edited);
  assert(saved===source.replace('test','changed'),`Text edit neither loses nor adds blank lines: ${label}`);
  loaded=codec.load(saved);
  assert(JSON.stringify(paragraphTexts(loaded))===JSON.stringify(['changed',...expected.slice(1)]),`Edited spacing survives reload: ${label}`);
  if(empty) {
   const filled=structuredClone(loaded);filled.content![1].content=[{type:'text',text:'filled'}];
   const filledSource=`changed${newline.repeat(2)}filled${newline.repeat(2*empty)}test1`;
   assert(codec.save(filled)===filledSource,`Typing into one blank paragraph preserves the others: ${label}`);
   const removed=structuredClone(loaded);removed.content!.splice(1,1);
   const reduced=`changed${newline.repeat(2*empty)}test1`;
   assert(codec.save(removed)===reduced,`Delete exactly one empty paragraph: ${label}`);
   const reloaded=codec.load(reduced);
   assert(paragraphTexts(reloaded).length===empty+1,`Deleted blank does not reappear: ${label}`);
   assert(codec.save(reloaded)===reduced,`Deletion remains stable: ${label}`);
  }
  codec.load('');
  const typed=editor.schema.nodeFromJSON({type:'doc',content:[
   {type:'paragraph',content:[{type:'text',text:'test'}]},
   ...Array.from({length:empty},()=>({type:'paragraph'})),
   {type:'paragraph',content:[{type:'text',text:'test1'}]},
  ]}).toJSON();
  const typedSaved=codec.save(typed);
  assert(JSON.stringify(paragraphTexts(codec.load(typedSaved)))===JSON.stringify(expected),`New editor paragraphs survive save/reopen: ${label}`);
 }
 for(const newline of ['\n','\r\n']) for(let leading=0;leading<=3;leading++) for(let trailing=0;trailing<=3;trailing++) {
  const label=`${newline==='\n'?'LF':'CRLF'}, ${leading} leading / ${trailing} trailing`;
  const source=`${newline.repeat(2*leading)}test${newline.repeat(2*trailing)}`;
  const loaded=codec.load(source);
  const expected=[...Array<string>(leading).fill(''),'test',...Array<string>(trailing).fill('')];
  assert(JSON.stringify(paragraphTexts(loaded))===JSON.stringify(expected),`Boundary empty paragraphs: ${label}`);
  assert(codec.save(loaded)===source,`Boundary spacing remains exact: ${label}`);
  const edited=structuredClone(loaded);edited.content![leading].content![0].text='changed';
  const saved=codec.save(edited);
  assert(saved===source.replace('test','changed'),`Boundary spacing survives text edit: ${label}`);
  assert(paragraphTexts(codec.load(saved)).length===expected.length,`Boundary spacing survives reload: ${label}`);
  if(leading) {
   const removed=structuredClone(loaded);removed.content!.splice(0,1);
   assert(codec.save(removed)===source.slice(newline.length*2),`Delete one leading empty paragraph: ${label}`);
  }
  if(trailing) {
   const removed=structuredClone(loaded);removed.content!.pop();
   assert(codec.save(removed)===source.slice(0,-newline.length*2),`Delete one trailing empty paragraph: ${label}`);
  }
 }
 for(const newline of ['\n','\r\n']) for(let pairs=0;pairs<=5;pairs++) {
  const source=newline.repeat(pairs*2),label=`${newline==='\n'?'LF':'CRLF'}, ${pairs} whitespace-only pairs`;
  let loaded=codec.load(source);
  assert(paragraphTexts(loaded).length===pairs+1&&paragraphTexts(loaded).every(text=>text===''),`Empty documents keep editor paragraphs: ${label}`);
  for(let cycle=0;cycle<3;cycle++) {
   assert(codec.save(loaded)===source,`Empty document remains exact after reload ${cycle}: ${label}`);
   loaded=codec.load(codec.save(loaded));
  }
  const edited=structuredClone(loaded),middle=Math.floor(pairs/2);edited.content![middle].content=[{type:'text',text:'filled'}];
  assert(codec.save(edited)===`${newline.repeat(middle*2)}filled${newline.repeat((pairs-middle)*2)}`,`Fill one empty paragraph in blank document: ${label}`);
  if(pairs) {
   const removed=structuredClone(loaded);removed.content!.splice(Math.floor(pairs/2),1);
   assert(codec.save(removed)===newline.repeat((pairs-1)*2),`Delete one paragraph from blank document: ${label}`);
  }
 }
 for(let paragraphs=1;paragraphs<=6;paragraphs++) {
  codec.load('');
  const blank=editor.schema.nodeFromJSON({type:'doc',content:Array.from({length:paragraphs},()=>({type:'paragraph'}))}).toJSON();
  const saved=codec.save(blank);
  assert(saved==='\n'.repeat((paragraphs-1)*2),`${paragraphs} new empty paragraphs use exactly ${paragraphs-1} separators`);
  assert(paragraphTexts(codec.load(saved)).length===paragraphs,`${paragraphs} new empty paragraphs survive save/reopen`);
 }
 const hardBreakSource='test  \ntest1';
 const hardBreakDoc=codec.load(hardBreakSource);
 assert(hardBreakDoc.content!.length===1&&hardBreakDoc.content![0].content?.filter(node=>node.type==='hardBreak').length===1,'A single Shift+Enter stays an inline hard break');
 assert(codec.save(hardBreakDoc)===hardBreakSource,'A single Shift+Enter keeps its portable Markdown');
 editor.destroy();return checks;
}
