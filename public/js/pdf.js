// Emakimono-style PDF keepsake via jsPDF (UMD global).

const WASHI = [245, 240, 230];
const SUMI = [28, 26, 23];
const VERMILLION = [199, 62, 58];

export function scrollToPdf(scroll) {
  const { jsPDF } = window.jspdf;
  const doc = new jsPDF({ unit: "mm", format: "a4" });
  const W = doc.internal.pageSize.getWidth();
  const H = doc.internal.pageSize.getHeight();
  const M = 20;
  let y = 0;

  const paintBg = () => {
    doc.setFillColor(...WASHI);
    doc.rect(0, 0, W, H, "F");
  };

  const ensureRoom = (needed) => {
    if (y + needed > H - M) {
      doc.addPage();
      paintBg();
      y = M;
    }
  };

  // title page
  paintBg();
  doc.setFillColor(...VERMILLION);
  doc.roundedRect(W / 2 - 9, 60, 18, 18, 2, 2, "F");
  doc.setTextColor(...SUMI);
  doc.setFont("times", "bold");
  doc.setFontSize(26);
  doc.text(scroll.title || "An Inkbound Scroll", W / 2, 100, { align: "center" });
  doc.setFont("times", "italic");
  doc.setFontSize(11);
  doc.text(new Date(scroll.savedAt || Date.now()).toLocaleDateString(), W / 2, 112, { align: "center" });
  doc.addPage();
  paintBg();
  y = M;

  doc.setTextColor(...SUMI);
  for (const entry of scroll.history) {
    if (entry.kind === "write" && entry.text) {
      ensureRoom(16);
      doc.setFont("times", "italic");
      doc.setFontSize(13);
      doc.setTextColor(...VERMILLION);
      doc.text(`「 ${entry.text} 」`, W / 2, y + 4, { align: "center" });
      doc.setTextColor(...SUMI);
      y += 14;
    }
    if (entry.drawing) {
      const imgW = 90;
      const imgH = imgW * 0.5; // canvas is 2:1
      ensureRoom(imgH + 14);
      doc.addImage(entry.drawing, "PNG", (W - imgW) / 2, y, imgW, imgH);
      y += imgH + 4;
      if (entry.recognition) {
        doc.setFont("times", "italic");
        doc.setFontSize(10);
        doc.setTextColor(...VERMILLION);
        doc.text(`~ ${entry.recognition} ~`, W / 2, y, { align: "center" });
        doc.setTextColor(...SUMI);
        y += 8;
      }
    }
    doc.setFont("times", "normal");
    doc.setFontSize(12);
    for (const p of entry.paragraphs || []) {
      const lines = doc.splitTextToSize(p, W - M * 2);
      ensureRoom(lines.length * 6 + 6);
      doc.text(lines, M, y);
      y += lines.length * 6 + 6;
    }
  }

  ensureRoom(30);
  doc.setFont("times", "bold");
  doc.setFontSize(20);
  doc.setTextColor(...VERMILLION);
  doc.text("~ fin ~", W / 2, y + 12, { align: "center" });

  const safe = (scroll.title || "scroll").replace(/[^a-z0-9]+/gi, "-").toLowerCase();
  doc.save(`inkbound-${safe}.pdf`);
}
