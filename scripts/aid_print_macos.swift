import AppKit
import PDFKit

guard CommandLine.arguments.count == 2,
      let pdf = PDFDocument(url: URL(fileURLWithPath: CommandLine.arguments[1])),
      let operation = pdf.printOperation(for: NSPrintInfo.shared, scalingMode: .pageScaleDownToFit, autoRotate: true)
else { exit(2) }

let app = NSApplication.shared
app.setActivationPolicy(.regular)
app.activate()
operation.showsPrintPanel = true
let submitted = operation.run()
exit(submitted && operation.printInfo.jobDisposition == .spool ? 0 : 1)
