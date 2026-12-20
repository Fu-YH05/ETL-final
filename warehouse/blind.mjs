import fs from 'node:fs/promises'
import {Workbook, SpreadsheetFile, FileBlob} from '@oai/artifact-tool'
const [folder,out]=process.argv.slice(2)
const jobs=JSON.parse(await fs.readFile(folder+'/jobs.json','utf8'))
await fs.mkdir(out,{recursive:true})
for(const [person,groups] of Object.entries(jobs)){
 const w=Workbook.create(), names=['商品分类','评论情感']
 const path=out+'/blind-'+person+'.xlsx'
 if(await fs.stat(path).catch(()=>null)) throw Error('请使用新输出目录')
 for(const [i,rows] of groups.entries()){
  const s=w.worksheets.add(names[i]),r=a=>s.getRange(a),n=rows.length+3
  const labels=i?['positive','neutral','negative']:['movie','series','boxset','non_film','unclear']
  const data=rows.map(row=>[...row.map(v=>v.startsWith('=')?"'"+v:v),null,null,null])
  r('A1:F'+n).values=[
   [person,names[i]+'独立标注',i?'通读正文。长评论可在编辑栏展开全文。':'核对标题与候选证据。证据不足选 unclear。','已填两项',null,'共 '+rows.length+' 条'],
   ['编号','请保留原文',i?'positive 推荐，neutral 中性或褒贬相当，negative 不推荐':'movie 单片，series 剧集，boxset 多片合集，non_film 非影视','必填','必填','存疑时写明理由'],
   ['样本号',i?'片名':'ASIN 与商品标题',i?'评论正文':'参考信息','人工标签','把握程度','判断依据'],...data]
  r('G3').values=[['进度']]
  r('G4:G'+n).formulas=rows.map((_,j)=>['=IF(AND(D'+(4+j)+'<>"",E'+(4+j)+'<>""),"完成","待填")'])
  r('E1').formulas=[['=COUNTIF(G4:G'+n+',"完成")']]
  const table=s.tables.add('A3:G'+n,true,'Blind'+i)
  table.style='TableStyleLight1'
  r('A1:F'+n).format={font:{name:'Helvetica Neue',size:10,color:'#163449'},verticalAlignment:'center',wrapText:true}
  ;[12,32,i?97:61,18,16,26].forEach((width,j)=>s.getCell(0,j).format.columnWidth=width)
  r('A1:F1').format={fill:'#12445A',font:{name:'Helvetica Neue',bold:true,color:'#FFFFFF',size:10},rowHeight:30}
  r('A2:F2').format={fill:'#E4F3F1',rowHeight:32}
  r('A3:F3').format={fill:'#CADEE8',horizontalAlignment:'center',rowHeight:24,font:{name:'Helvetica Neue',size:10,bold:true,color:'#173D51'}}
  r('D4:E'+n).format.fill='#FFF3CE'
  for(const [col,values] of [['D',labels],['E',['high','medium','low']]])
    r(col+'4:'+col+n).dataValidation={rule:{type:'list',values}}
  rows.forEach(([id,t,b],j)=>s.getCell(j+3,2).format.rowHeight=Math.min(398,Math.max(52,18*(1+Math.ceil(Math.max(t.length/27,b.length/(i?86:40)))))))
  r('G1:G'+n).format.columnWidth=13
  r('G1').format.fill='#12445A'
  r('G3').format.fill='#CADEE8'
  r('E1').format.horizontalAlignment='center'
  s.freezePanes.freezeRows(3)
 }
 w.recalculate()
 await (await SpreadsheetFile.exportXlsx(w)).save(path)
 const check=await SpreadsheetFile.importXlsx(await FileBlob.load(path))
 for(const [i,name] of names.entries()){
  const s=check.worksheets.getItem(name)
  await check.inspect({kind:'table',range:name+'!A1:F4',include:'values,formulas',tableMaxRows:4,tableMaxCols:6})
  const png=await check.render({sheetName:name,range:'A1:F5',scale:0.65,format:'png'})
  await fs.writeFile(folder+'/'+person+i+'.png',new Uint8Array(await png.arrayBuffer()))
  s.getRange('D4:E4').values=[[i?'neutral':'movie','high']]
  check.recalculate()
  console.log(person,name,s.getRange('E1').values)
 }
}
