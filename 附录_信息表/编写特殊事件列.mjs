import fs from "node:fs/promises";
import path from "node:path";
import { createRequire } from "node:module";
import { fileURLToPath, pathToFileURL } from "node:url";

const stage = path.join(path.dirname(fileURLToPath(import.meta.url)), "信息表");
const bundled = createRequire(path.join(process.argv[2], "package.json"));
const { FileBlob, SpreadsheetFile } = await import(pathToFileURL(bundled.resolve("@oai/artifact-tool")).href);
const workbook = await SpreadsheetFile.importXlsx(await FileBlob.load(path.join(stage, "原表.xlsx")));
const sheet = workbook.worksheets.getItem("被试完整信息");
const updates = JSON.parse(await fs.readFile(path.join(stage, "事件单元格.json"), "utf8"));

const before = await workbook.render({ sheetName: sheet.name, range: "AA67:AB71", scale: 1, format: "png" });
await fs.writeFile(path.join(stage, "修改前预览.png"), new Uint8Array(await before.arrayBuffer()));
for (const [address, value] of Object.entries(updates)) {
  sheet.getRange(address).values = [[value]];
}
sheet.getRange("AC1:AC749").format.wrapText = true;
sheet.getRange("AC1:AC749").format.columnWidth = 52;
const authored = await SpreadsheetFile.exportXlsx(workbook);
await authored.save(path.join(stage, "新增列草稿.xlsx"));
