"""A forwarded message is a preserved original, separate from the user's reply."""
from html import escape
from html.parser import HTMLParser
import re
from urllib.parse import urlsplit


class ForwardHTML(HTMLParser):
    tags=set('a abbr address article b blockquote br caption center code dd div dl dt em figcaption figure font h1 h2 h3 h4 h5 h6 hr header footer i img li main nav ol p pre section s small span strong style sub sup table tbody td tfoot th thead tr u ul'.split())
    blocked=set('applet audio button embed form iframe math noscript object script select svg template textarea video'.split())
    void={'br','hr','img'}
    attrs=set('class id title align valign width height bgcolor border cellpadding cellspacing colspan rowspan color face size dir lang'.split())

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.output=[];self.skip=[];self.stack=[];self.css=None;self.nodes=0

    @staticmethod
    def style(value):
        return '' if re.search(r'url\s*\(|@import|expression|behavior|-moz-binding|\\',value,re.I) else value.replace('<',r'\3c ')

    @staticmethod
    def url(value,image=False):
        try:
            u=urlsplit(value)
            return bool(u.scheme in (('http','https') if image else ('http','https','mailto')) and not u.username and not u.password and (u.hostname or u.scheme=='mailto') and not any(ord(c)<32 for c in value))
        except ValueError:return False

    def handle_starttag(self,tag,attrs):
        self.nodes+=1
        if self.nodes>30000 or len(self.stack)+len(self.skip)>60:raise ValueError('Mail layout too complex')
        if self.skip or tag in self.blocked:
            if tag not in {'br','hr','img','input','embed'}:self.skip.append(tag)
            return
        if tag not in self.tags:return
        if tag=='style':self.css=[];return
        values=[]
        for key,value in attrs:
            if value is None:continue
            if key in self.attrs:values.append((key,value))
            elif key=='style':
                if safe:=self.style(value):values.append((key,safe))
            elif key=='href' and tag=='a' and self.url(value):values.append((key,value))
            elif key=='src' and tag=='img' and self.url(value,True):values.append((key,value))
            elif key=='alt' and tag=='img':values.append((key,value))
        self.output.append('<'+tag+''.join(' '+k+'="'+escape(v,quote=True)+'"' for k,v in values)+'>')
        if tag not in self.void:self.stack.append(tag)

    def handle_endtag(self,tag):
        if self.skip:
            if tag in self.skip:self.skip=self.skip[:self.skip.index(tag)]
            return
        if tag=='style' and self.css is not None:
            if safe:=self.style(''.join(self.css)):self.output.append('<style>'+safe+'</style>')
            self.css=None;return
        if tag in self.stack:
            while self.stack:
                current=self.stack.pop();self.output.append('</'+current+'>')
                if current==tag:break

    def handle_startendtag(self,tag,attrs):
        self.handle_starttag(tag,attrs)
        if tag not in self.void:self.handle_endtag(tag)

    def handle_data(self,data):
        if self.skip:return
        if self.css is not None:self.css.append(data)
        else:self.output.append(escape(data.replace('\0','')))


def snapshot(source):
    html=source.get('body_html') or ''
    if html:
        parser=ForwardHTML()
        try:
            parser.feed(html[:120000]);parser.close()
            while parser.stack:parser.output.append('</'+parser.stack.pop()+'>')
            html=''.join(parser.output)
        except ValueError:html=''
    text=re.sub(r'\n[ \t]*\n(?:[ \t]*\n)+','\n\n',(source.get('body') or '').replace('\r\n','\n')).strip()
    return {key:str(source.get(key) or '') for key in ('reference_id','subject','sender','to','sent')}|dict(body=text,body_html=html,external_images=source.get('external_images') or [],truncated=bool(source.get('truncated')))


def content(body,html,original):
    if not original:return body,html
    heading='Weitergeleitete Nachricht\n'+'\n'.join(label+': '+original.get(key,'') for key,label in [('sender','Von'),('sent','Datum'),('subject','Betreff'),('to','An')] if original.get(key))
    text=body.rstrip()+'\n\n'+heading+'\n\n'+original['body']
    def paragraphs(value):return '<p>'+escape(value).replace('\n\n','</p><p>').replace('\n','<br>')+'</p>'
    markup=(html or paragraphs(body))+'<hr>'+paragraphs(heading)+'<blockquote>'+(original['body_html'] or paragraphs(original['body']))+'</blockquote>'
    return text.lstrip(),markup
