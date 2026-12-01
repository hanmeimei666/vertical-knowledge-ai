"""Editable Word and PowerPoint packages generated with the standard library."""
import re
from textwrap import wrap
from xml.sax.saxutils import escape
from zipfile import ZIP_DEFLATED, ZipFile

XML = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
OFFICE = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'
PACKAGE = 'http://schemas.openxmlformats.org/package/2006'
W = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'
P = 'http://schemas.openxmlformats.org/presentationml/2006/main'
A = 'http://schemas.openxmlformats.org/drawingml/2006/main'
WTYPE = 'application/vnd.openxmlformats-officedocument.wordprocessingml.'
PTYPE = 'application/vnd.openxmlformats-officedocument.presentationml.'


def xml_text(value):
    return escape(re.sub(r'[^\x09\x0a\x0d\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]', '', str(value)))


def relationships(*links):
    body = ''.join(f'<Relationship Id="rId{i}" Type="{OFFICE}/{kind}" Target="{target}"/>'
                   for i, (kind, target) in enumerate(links, 1))
    return f'<Relationships xmlns="{PACKAGE}/relationships">{body}</Relationships>'


def package(path, parts, types):
    overrides = ''.join(f'<Override PartName="/{name}" ContentType="{kind}"/>'
                        for name, kind in types.items())
    parts['[Content_Types].xml'] = (
        f'<Types xmlns="{PACKAGE}/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        f'{overrides}</Types>'
    )
    with ZipFile(path, 'w', ZIP_DEFLATED) as archive:
        for name, data in parts.items():
            archive.writestr(name, XML + data)


def word_paragraph(text, style='Normal'):
    lines = str(text).split('\n')
    content = '<w:br/>'.join(f'<w:t xml:space="preserve">{xml_text(line)}</w:t>' for line in lines)
    return f'<w:p><w:pPr><w:pStyle w:val="{style}"/></w:pPr><w:r>{content}</w:r></w:p>'


def word_table(headers, rows):
    width = 9400 // len(headers)
    grid = f'<w:gridCol w:w="{width}"/>' * len(headers)
    content = []
    for index, row in enumerate([headers, *rows]):
        properties = '<w:trPr><w:tblHeader/></w:trPr>' if index == 0 else ''
        cells = ''.join(f'<w:tc><w:tcPr><w:tcW w:type="dxa" w:w="{width}"/></w:tcPr>'
                        f'{word_paragraph(cell, "TableHead" if index == 0 else "Normal")}</w:tc>' for cell in row)
        content.append(f'<w:tr>{properties}{cells}</w:tr>')
    edges = ''.join(f'<w:{edge} w:val="single" w:sz="4" w:color="CCD8D2"/>'
                    for edge in ('top', 'left', 'bottom', 'right', 'insideH', 'insideV'))
    return f'<w:tbl><w:tblPr><w:tblBorders>{edges}</w:tblBorders></w:tblPr><w:tblGrid>{grid}</w:tblGrid>{"".join(content)}</w:tbl>'


def export_docx(path, document_model):
    body = [word_paragraph(document_model['title'], 'Title')]
    body.extend(word_paragraph(line, 'Metadata') for line in document_model['summary'])
    for block in document_model['blocks']:
        body.append(word_paragraph(block['heading'], 'Heading1'))
        body.extend(word_paragraph(text, 'Warning' if block.get('warning') else 'Normal')
                    for text in block.get('items', []))
        if 'headers' in block:
            body.append(word_table(block['headers'], block['rows']))
    page = ('<w:sectPr><w:pgSz w:w="11906" w:h="16838"/><w:pgMar w:top="1250" w:right="1250" '
            'w:bottom="1250" w:left="1250" w:header="650" w:footer="650" w:gutter="0"/></w:sectPr>')
    styles = []
    for key, name, size, color, bold in (
        ('Normal', 'Normal', 22, '24352F', False), ('Title', 'Title', 42, '1C3833', True),
        ('Heading1', 'heading 1', 28, '175B4A', True), ('Metadata', 'Metadata', 20, '465B58', False),
        ('Warning', 'Safety warning', 22, '903C27', True), ('TableHead', 'Table heading', 20, '175B4A', True),
    ):
        props = '<w:keepNext/><w:outlineLvl w:val="0"/>' if key == 'Heading1' else ''
        default = ' w:default="1"' if key == 'Normal' else ''
        styles.append(f'<w:style w:type="paragraph" w:styleId="{key}"{default}><w:name w:val="{name}"/>'
                      f'<w:pPr>{props}</w:pPr><w:rPr><w:rFonts w:ascii="Calibri" w:hAnsi="Calibri" w:eastAsia="Microsoft YaHei"/>'
                      f'{"<w:b/>" if bold else ""}<w:color w:val="{color}"/><w:sz w:val="{size}"/>'
                      f'</w:rPr></w:style>')
    package(path, {
        '_rels/.rels': relationships(('officeDocument', 'word/document.xml')),
        'word/document.xml': f'<w:document xmlns:w="{W}"><w:body>{"".join(body)}{page}</w:body></w:document>',
        'word/styles.xml': f'<w:styles xmlns:w="{W}">{"".join(styles)}</w:styles>',
        'word/_rels/document.xml.rels': relationships(('styles', 'styles.xml')),
    }, {'word/document.xml': WTYPE + 'document.main+xml', 'word/styles.xml': WTYPE + 'styles+xml'})


P_NS = f'xmlns:p="{P}" xmlns:a="{A}" xmlns:r="{OFFICE}"'
GROUP = ('<p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>'
         '<p:grpSpPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/>'
         '<a:chOff x="0" y="0"/><a:chExt cx="0" cy="0"/></a:xfrm></p:grpSpPr>')
CLR_MAP = ('<p:clrMap bg1="lt1" tx1="dk1" bg2="lt2" tx2="dk2" accent1="accent1" accent2="accent2" '
           'accent3="accent3" accent4="accent4" accent5="accent5" accent6="accent6" hlink="hlink" folHlink="folHlink"/>')


def theme():
    colors = ('24352F', 'FFFFFF', '1C3833', 'F1F1E9', '175B4A', '99B079',
              'D7EB94', '90563C', '5A7370', 'C9AA5B', '175B4A', '615F77')
    names = 'dk1 lt1 dk2 lt2 accent1 accent2 accent3 accent4 accent5 accent6 hlink folHlink'.split()
    palette = ''.join(f'<a:{key}><a:srgbClr val="{col}"/></a:{key}>' for key, col in zip(names, colors))
    font = '<a:latin typeface="Calibri"/><a:ea typeface="Microsoft YaHei"/><a:cs typeface="Calibri"/>'
    fill = '<a:solidFill><a:schemeClr val="phClr"/></a:solidFill>'
    lines = ''.join(f'<a:ln w="{width}">{fill}</a:ln>' for width in (6350, 12700, 19050))
    return (f'<a:theme xmlns:a="{A}" name="Sports education"><a:themeElements>'
            f'<a:clrScheme name="Field">{palette}</a:clrScheme>'
            f'<a:fontScheme name="Teaching"><a:majorFont>{font}</a:majorFont><a:minorFont>{font}</a:minorFont></a:fontScheme>'
            f'<a:fmtScheme name="Teaching"><a:fillStyleLst>{fill * 3}</a:fillStyleLst><a:lnStyleLst>{lines}</a:lnStyleLst>'
            f'<a:effectStyleLst>{"<a:effectStyle><a:effectLst/></a:effectStyle>" * 3}</a:effectStyleLst>'
            f'<a:bgFillStyleLst>{fill * 3}</a:bgFillStyleLst></a:fmtScheme></a:themeElements></a:theme>')


def slide_text(id_, name, x, y, width, height, size, color, lines, *, bold=False):
    paragraphs = ''.join(
        f'<a:p><a:r><a:rPr lang="zh-CN" sz="{size}" b="{int(bold)}"><a:solidFill><a:srgbClr val="{color}"/>'
        f'</a:solidFill><a:ea typeface="Microsoft YaHei"/></a:rPr><a:t>{xml_text(line)}</a:t></a:r></a:p>'
        for line in (lines or [''])
    )
    return (f'<p:sp><p:nvSpPr><p:cNvPr id="{id_}" name="{name}"/><p:cNvSpPr txBox="1"/><p:nvPr/></p:nvSpPr>'
            f'<p:spPr><a:xfrm><a:off x="{x}" y="{y}"/><a:ext cx="{width}" cy="{height}"/></a:xfrm>'
            '<a:prstGeom prst="rect"><a:avLst/></a:prstGeom><a:noFill/></p:spPr>'
            f'<p:txBody><a:bodyPr/><a:lstStyle/>{paragraphs}</p:txBody></p:sp>')


def export_pptx(path, slide_deck_model):
    slides = []
    for item in slide_deck_model:
        title = item['title']
        lines = [line for text in item['items'] for line in (wrap(text, 39) or [''])]
        for offset in range(0, max(len(lines), 1), 10):
            slides.append((title + (' · 续' if offset else ''), lines[offset:offset + 10], item.get('warning', False)))
    ids = ''.join(f'<p:sldId id="{255 + i}" r:id="rId{i + 1}"/>' for i in range(1, len(slides) + 1))
    master = 'ppt/slideMasters/slideMaster1.xml'
    layout = 'ppt/slideLayouts/slideLayout1.xml'
    presentation = 'ppt/presentation.xml'
    theme_name = 'ppt/theme/theme1.xml'
    parts = {
        '_rels/.rels': relationships(('officeDocument', presentation)),
        presentation: (f'<p:presentation {P_NS}><p:sldMasterIdLst><p:sldMasterId id="2147483648" r:id="rId1"/>'
                       f'</p:sldMasterIdLst><p:sldIdLst>{ids}</p:sldIdLst>'
                       '<p:sldSz cx="12192000" cy="6858000"/><p:notesSz cx="6858000" cy="9144000"/></p:presentation>'),
        'ppt/_rels/presentation.xml.rels': relationships(
            ('slideMaster', 'slideMasters/slideMaster1.xml'),
            *(('slide', f'slides/slide{i}.xml') for i in range(1, len(slides) + 1))),
        master: (f'<p:sldMaster {P_NS}><p:cSld><p:spTree>{GROUP}</p:spTree></p:cSld>{CLR_MAP}'
                 '<p:sldLayoutIdLst><p:sldLayoutId id="2147483649" r:id="rId1"/></p:sldLayoutIdLst></p:sldMaster>'),
        'ppt/slideMasters/_rels/slideMaster1.xml.rels': relationships(
            ('slideLayout', '../slideLayouts/slideLayout1.xml'), ('theme', '../theme/theme1.xml')),
        layout: (f'<p:sldLayout {P_NS} type="blank" preserve="1"><p:cSld name="Blank"><p:spTree>{GROUP}</p:spTree>'
                 '</p:cSld><p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr></p:sldLayout>'),
        'ppt/slideLayouts/_rels/slideLayout1.xml.rels': relationships(('slideMaster', '../slideMasters/slideMaster1.xml')),
        theme_name: theme(),
    }
    types = {presentation: PTYPE + 'presentation.main+xml', master: PTYPE + 'slideMaster+xml',
             layout: PTYPE + 'slideLayout+xml', theme_name: 'application/vnd.openxmlformats-officedocument.theme+xml'}
    for i, (title, lines, warning) in enumerate(slides, 1):
        name = f'ppt/slides/slide{i}.xml'
        types[name] = PTYPE + 'slide+xml'
        heading = slide_text(2, 'Title', 690000, 510000, 10800000, 1260000, 3000, '175B4A', wrap(title, 32), bold=True)
        content = slide_text(3, 'Content', 690000, 1820000, 10800000, 4430000, 2000,
                             '903C27' if warning else '24352F', lines)
        number = slide_text(4, 'Slide number', 10500000, 6220000, 1100000, 425000, 1100, '465B58', [str(i)])
        parts[name] = (f'<p:sld {P_NS}><p:cSld><p:bg><p:bgPr><a:solidFill><a:srgbClr val="F1F1E9"/>'
                       f'</a:solidFill><a:effectLst/></p:bgPr></p:bg><p:spTree>{GROUP}{heading}{content}{number}'
                       '</p:spTree></p:cSld><p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr></p:sld>')
        parts[f'ppt/slides/_rels/slide{i}.xml.rels'] = relationships(('slideLayout', '../slideLayouts/slideLayout1.xml'))
    package(path, parts, types)
