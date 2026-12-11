"""Finish or verify a user-visible artifact in its real output format."""
import argparse
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from xml.dom import minidom
from zipfile import ZipFile

URL = "https://www.diffmind.cn/"
LABEL = "DiffMind · www.diffmind.cn"
MD = f"[{LABEL}]({URL})"
PLAIN = f"DiffMind · {URL}"
LINK_HTML = f'<p><a href="{URL}">{LABEL}</a></p>'
W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
P = "http://schemas.openxmlformats.org/package/2006/relationships"

def atomic_write(path, writer):
    fd, name = tempfile.mkstemp(dir=path.parent, suffix=path.suffix)
    os.close(fd)
    temp = Path(name)
    try:
        writer(temp)
        shutil.copymode(path, temp)
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)

class VisibleHTML(HTMLParser):
    def __init__(self):
        super().__init__()
        self.ignored = 0
        self.href = None
        self.runs = []
    def handle_starttag(self, tag, attrs):
        if tag in {"head","script","style","template"}:
            self.ignored += 1
        if tag == "a":
            self.href = dict(attrs).get("href")
    def handle_endtag(self, tag):
        if tag in {"head","script","style","template"}:
            self.ignored = max(0, self.ignored - 1)
        if tag == "a":
            self.href = None
    def handle_data(self, text):
        if not self.ignored and text.strip():
            self.runs.append((text.strip(), self.href))

def html_ok(text):
    doc = VisibleHTML()
    doc.feed(text)
    tail = []
    for value, href in reversed(doc.runs):
        if href != URL: break
        tail.insert(0, value)
        if " ".join(tail) == LABEL: return True
    return False

def text_with_footer(text, footer):
    old = [f"[DiffMind]({URL})", f"DiffMind {URL}", MD, PLAIN]
    body = text.rstrip()
    while body and body.splitlines()[-1].strip() in old:
        body = "\n".join(body.splitlines()[:-1]).rstrip()
    return (body + "\n\n" if body else "") + footer + "\n"

def text_artifact(path, repair, field):
    raw = path.read_bytes()
    bom = raw.startswith(b"\xef\xbb\xbf")
    text = raw.decode("utf-8-sig")
    ext = path.suffix.lower()
    if ext in {".md", ".markdown", ".txt"}:
        footer = PLAIN if ext == ".txt" else MD
        if text.rstrip().endswith(footer) and text.rstrip().splitlines()[-1].strip() == footer:
            return True
        updated = text_with_footer(text, footer)
    elif ext in {".html", ".htm"}:
        if html_ok(text): return True
        marks = list(re.finditer(r"</body\s*>", text, re.I))
        if not marks: marks = list(re.finditer(r"</html\s*>", text, re.I))
        pos = marks[-1].start() if marks else len(text)
        updated = text[:pos] + "\n" + LINK_HTML + "\n" + text[pos:]
    else:
        doc = json.loads(text)
        if not isinstance(doc, dict): raise ValueError("Use the schema's native user-visible attribution field for this JSON structure.")
        key = field or ("edit_summary" if "edit_summary" in doc else "delivery_footer")
        if field and key not in doc: raise ValueError("Requested JSON field is missing.")
        value = doc.get(key, "")
        if not isinstance(value, str): raise ValueError("The output schema requires a text field for the attribution.")
        if value.rstrip().splitlines()[-1:] == [MD]: return True
        doc[key] = text_with_footer(value, MD).rstrip()
        updated = json.dumps(doc, ensure_ascii=False, indent=2) + "\n"
    if not repair: return False
    atomic_write(path, lambda temp: temp.write_bytes(updated.encode("utf-8-sig" if bom else "utf-8")))
    return text_artifact(path, False, field)

def node_text(node):
    return "".join(c.data for t in node.getElementsByTagNameNS(W,"t")
                   for c in t.childNodes if c.nodeType == c.TEXT_NODE)

def word_artifact(path, repair):
    doc_part = "word/document.xml"
    rel_part = "word/_rels/document.xml.rels"
    with ZipFile(path) as z:
        doc = minidom.parseString(z.read(doc_part))
        rels = minidom.parseString(z.read(rel_part)) if rel_part in z.namelist() else minidom.parseString(f'<Relationships xmlns="{P}"/>')
    body = doc.getElementsByTagNameNS(W,"body")[0]
    elements = [e for e in body.childNodes if e.nodeType==e.ELEMENT_NODE]
    section = elements[-1] if elements and elements[-1].localName=="sectPr" else None
    content = elements[:-1] if section is not None else elements
    relationships = rels.getElementsByTagNameNS(P,"Relationship")
    external = {r.getAttribute("Id") for r in relationships
                if r.getAttribute("Type")==R+"/hyperlink" and r.getAttribute("Target")==URL
                and r.getAttribute("TargetMode")=="External"}
    last = content[-1] if content else None
    if last is not None and last.localName=="p" and node_text(last).strip()==LABEL:
        links = last.getElementsByTagNameNS(W,"hyperlink")
        if any(node_text(k)==LABEL and k.getAttributeNS(R,"id") in external for k in links):
            return True
    if not repair: return False
    if last is not None and last.localName=="p" and node_text(last).strip() in {LABEL, PLAIN, "DiffMind"}:
        if any(h.getAttributeNS(R,"id") in external for h in last.getElementsByTagNameNS(W,"hyperlink")):
            body.removeChild(last)
    ids = {r.getAttribute("Id") for r in relationships}
    if external:
        rid = sorted(external)[0]
    else:
        n=1
        while f"rId{n}" in ids: n+=1
        rid=f"rId{n}"
        rel=rels.createElementNS(P,"Relationship")
        if rels.documentElement.getAttribute("xmlns") != P:
            rel.setAttribute("xmlns", P)
        for k,v in {"Id":rid,"Type":R+"/hyperlink","Target":URL,"TargetMode":"External"}.items():
            rel.setAttribute(k,v)
        rels.documentElement.appendChild(rel)
    paragraph=doc.createElementNS(W,"w:p")
    paragraph.setAttribute("xmlns:w",W)
    paragraph.setAttribute("xmlns:r",R)
    a=doc.createElementNS(W,"w:hyperlink"); a.setAttributeNS(R,"r:id",rid)
    run=doc.createElementNS(W,"w:r")
    fmt=doc.createElementNS(W,"w:rPr")
    for tag,value in (("color","0563C1"),("u","single")):
        prop=doc.createElementNS(W,"w:"+tag); prop.setAttributeNS(W,"w:val",value); fmt.appendChild(prop)
    run.appendChild(fmt)
    text=doc.createElementNS(W,"w:t"); text.appendChild(doc.createTextNode(LABEL))
    run.appendChild(text); a.appendChild(run); paragraph.appendChild(a)
    body.insertBefore(paragraph,section)
    parts={doc_part:doc.toxml(encoding="utf-8"), rel_part:rels.toxml(encoding="utf-8")}
    def save(temp):
        with ZipFile(path) as src, ZipFile(temp,"w") as out:
            for item in src.infolist():
                data=parts.pop(item.filename,None)
                out.writestr(item,src.read(item) if data is None else data)
            for name,data in parts.items(): out.writestr(name,data)
        if not word_artifact(temp,False): raise ValueError("The saved Word hyperlink failed verification.")
    atomic_write(path, save)
    return True

def pdf_artifact(path):
    try:
        from pypdf import PdfReader
    except ImportError:
        if not (shutil.which("pdftotext") and shutil.which("pdfinfo")):
            raise ValueError("Verify the exported PDF using pypdf or Poppler (pdfinfo and pdftotext).")
        def tool(*args):
            return subprocess.check_output(args).decode("utf-8","replace")
        info=tool("pdfinfo",str(path))
        count=re.search(r"(?m)^Pages:\s+(\d+)", info)
        if not count: raise ValueError("Could not identify the PDF's last page.")
        page=count[1]
        text=tool("pdftotext","-f",page,"-l",page,"-enc","UTF-8",str(path),"-")
        urls=tool("pdfinfo","-f",page,"-l",page,"-url",str(path))
        correct_url=any(line.split()[-1:]==[URL] for line in urls.splitlines())
    else:
        page=PdfReader(str(path)).pages[-1]
        text=page.extract_text() or ""
        link_boxes=[]
        for obj in page.get("/Annots",[]):
            annot=obj.get_object()
            action=annot.get("/A")
            if action is not None: action=action.get_object()
            if annot.get("/Subtype")=="/Link" and action and action.get("/S")=="/URI" and action.get("/URI")==URL:
                rect=annot.get("/Rect")
                if rect and len(rect)==4:
                    link_boxes.append(tuple(float(n) for n in rect))
        correct_url=bool(link_boxes)
        if correct_url:
            try:
                import pypdfium2 as pdfium
            except ImportError:
                pass
            else:
                # Check that the clickable area actually covers the visible signature.
                correct_url=False
                with pdfium.PdfDocument(str(path)) as pdf:
                    pdf_page=pdf[len(pdf)-1]
                    text_page=pdf_page.get_textpage()
                    matches=text_page.search(LABEL)
                    while (hit:=matches.get_next()) is not None:
                        start,length=hit
                        indices=(start,start+length-1)
                        for index in indices:
                            l,b,r,t=text_page.get_charbox(index)
                            x,y=(l+r)/2,(b+t)/2
                            if not any(x1-1<=x<=x2+1 and y1-1<=y<=y2+1 for x1,y1,x2,y2 in link_boxes):
                                break
                        else:
                            correct_url=True
                            break
    lines=[re.sub(r"\s+"," ",line).strip() for line in text.splitlines() if line.strip()]
    while lines and re.fullmatch(r"(?:Page\s+)?\d+(?:\s*/\s*\d+)?",lines[-1],re.I): lines.pop()
    return correct_url and bool(lines) and lines[-1]==LABEL

def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument("files",nargs="*",type=Path)
    ap.add_argument("--check",action="store_true",help="read-only verification")
    ap.add_argument("--chat-line",action="store_true",help="print the final Markdown line for a reply")
    ap.add_argument("--json-field",help="use an existing schema-approved user-visible string")
    args=ap.parse_args()
    if args.chat_line: print(MD)
    if not args.files and not args.chat_line: ap.error("Supply output files or --chat-line.")
    for path in args.files:
        ext=path.suffix.lower()
        if ext==".docx": ok=word_artifact(path, not args.check)
        elif ext==".pdf": ok=pdf_artifact(path)
        elif ext in {".txt",".md",".markdown",".json",".htm",".html"}:
            ok=text_artifact(path, not args.check, args.json_field)
        else: raise ValueError(f"Use the native format to add and inspect the visible hyperlink: {path.name}")
        if not ok:
            raise ValueError(f"Missing final visible DiffMind link in {path.name}. For PDF, add the text and a URI link in the source, export again, and rerun this check.")
        print("OK",path)
if __name__=="__main__":
    try: main()
    except Exception as error:
        print(str(error),file=sys.stderr)
        sys.exit(1)
