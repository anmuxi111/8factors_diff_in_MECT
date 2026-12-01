import fs from "node:fs/promises";
import path from "node:path";
import { createRequire } from "node:module";
import { fileURLToPath, pathToFileURL } from "node:url";

const stage = path.join(path.dirname(fileURLToPath(import.meta.url)), "Info人口学核对");
const bundled = createRequire(path.join(process.argv[2], "package.json"));
const { FileBlob, Workbook, SpreadsheetFile } = await import(pathToFileURL(bundled.resolve("@oai/artifact-tool")).href);
const baseline = await SpreadsheetFile.importXlsx(await FileBlob.load(path.join(stage, "更新前备份.xlsx")));
const preview = await baseline.render({ sheetName: "被试完整信息", range: "A1:E7", format: "png" });
await fs.writeFile(path.join(stage, "原表局部.png"), new Uint8Array(await preview.arrayBuffer()));
const values = JSON.parse(await fs.readFile(path.join(stage, "提取结果.json"), "utf8"));
const book = Workbook.create();
const sheet = book.worksheets.add("Info 字段");
sheet.getRange(`A1:C${values.length}`).values = values;
const output = await SpreadsheetFile.exportXlsx(book);
await output.save(path.join(stage, "新增字段草稿.xlsx"));
