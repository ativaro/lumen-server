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
 editor.destroy();return checks;
}
