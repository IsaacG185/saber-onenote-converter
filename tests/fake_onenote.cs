// Stand-ins for OneNote and for WPF's ink classes, so that the helper can be
// tested on a computer that has neither. Compiled together with bridge.cs.
using System; using System.Collections.Generic; using System.IO; using System.Linq;
using System.Xml.Linq; using System.Windows; using System.Windows.Media;

namespace System.Windows {
    public struct Rect { public double X, Y, Width, Height; }
}
namespace System.Windows.Media {
    public struct Color { public byte A, R, G, B;
        public static Color FromArgb(byte a, byte r, byte g, byte b) { return new Color { A=a, R=r, G=g, B=b }; } }
    public struct Matrix { public double X, Y; public static Matrix Identity { get { return new Matrix(); } }
        public void Translate(double x, double y) { X += x; Y += y; } }
}
namespace System.Windows.Input {
    public struct StylusPoint { public double X, Y; public float PressureFactor;
        public StylusPoint(double x, double y, float p) { X=x; Y=y; PressureFactor=p; } }
    public class StylusPointCollection : List<StylusPoint> { }
}
namespace System.Windows.Ink {
    using System.Windows.Input;
    public enum StylusTip { Rectangle, Ellipse }
    public class DrawingAttributes { public double Width, Height; public Color Color; public StylusTip StylusTip;
        public bool IsHighlighter, IgnorePressure, FitToCurve; }
    public class Stroke { public StylusPointCollection StylusPoints; public DrawingAttributes DrawingAttributes;
        public Stroke(StylusPointCollection p, DrawingAttributes d) { StylusPoints=p; DrawingAttributes=d; }
        public StylusPointCollection GetBezierStylusPoints() { return StylusPoints; } }
    public class StrokeCollection : List<Stroke> {
        public StrokeCollection() { }
        public StrokeCollection(Stream s) { var r = new BinaryReader(s); if (r.ReadInt32() != 77) throw new ArgumentException("not ink");
            int n = r.ReadInt32(); while (n-- > 0) { var d = new DrawingAttributes { Width=r.ReadDouble(),
                Color=Color.FromArgb(r.ReadByte(), r.ReadByte(), r.ReadByte(), r.ReadByte()), IsHighlighter=r.ReadBoolean(), IgnorePressure=r.ReadBoolean() };
                d.Height = d.Width; var p = new StylusPointCollection(); int m = r.ReadInt32();
                while (m-- > 0) p.Add(new StylusPoint(r.ReadDouble(), r.ReadDouble(), r.ReadSingle())); Add(new Stroke(p, d)); } }
        public void Save(Stream s, bool compress) { var w = new BinaryWriter(s); w.Write(77); w.Write(Count);
            foreach (var k in this) { var d = k.DrawingAttributes; w.Write(d.Width); w.Write(d.Color.A); w.Write(d.Color.R); w.Write(d.Color.G); w.Write(d.Color.B);
                w.Write(d.IsHighlighter); w.Write(d.IgnorePressure); w.Write(k.StylusPoints.Count);
                foreach (var p in k.StylusPoints) { w.Write(p.X); w.Write(p.Y); w.Write(p.PressureFactor); } } w.Flush(); }
        public Rect GetBounds() { double a=1e9,b=1e9,c=-1e9,e=-1e9; foreach (var k in this) foreach (var p in k.StylusPoints) { double h=k.DrawingAttributes.Width/2;
            a=Math.Min(a,p.X-h); b=Math.Min(b,p.Y-h); c=Math.Max(c,p.X+h); e=Math.Max(e,p.Y+h); } return new Rect { X=a,Y=b,Width=c-a,Height=e-b }; }
        public void Transform(Matrix m, bool tip) { foreach (var k in this) for (int i=0;i<k.StylusPoints.Count;i++) { var p=k.StylusPoints[i];
            k.StylusPoints[i]=new StylusPoint(p.X+m.X,p.Y+m.Y,p.PressureFactor); } }
    }
}
namespace Saber2OneNote {
    static partial class Bridge { static IOneNote Connect() { return new FakeOneNote(); } }

    // Keeps its notebooks in the file named by FAKE_ONENOTE.
    class FakeOneNote : IOneNote {
        static readonly XNamespace N = "http://schemas.microsoft.com/office/onenote/2013/onenote";
        readonly string file = Environment.GetEnvironmentVariable("FAKE_ONENOTE");
        XElement Load() { return XElement.Load(file); }
        static XElement Find(XElement all, string id) { return all.DescendantsAndSelf().FirstOrDefault(e => (string)e.Attribute("ID") == id && e.Attribute("name") != null); }
        static XElement Must(XElement all, string id) { var e = Find(all, id); if (e == null) throw new System.Runtime.InteropServices.COMException("The object does not exist.", unchecked((int)0x80042014)); return e; }
        public void GetHierarchy(string start, int scope, out string xml, int schema) {
            var all = Load(); var from = new XElement(start == "" ? all : Must(all, start));
            foreach (var p in from.Descendants(N + "Page").Concat(from.DescendantsAndSelf(N + "Page")).Distinct().ToList()) { p.Nodes().Remove(); if (scope != 4 && scope != 0) p.Remove(); }
            if (scope == 2) from.Descendants().Where(e => e.Name != N + "Notebook").Remove();
            xml = from.ToString(); }
        public void UpdateHierarchy(string xml, int schema) { var all = Load(); var fresh = XElement.Parse(xml); var section = Must(all, (string)fresh.Attribute("ID"));
            var pages = fresh.Elements(N + "Page").Select(e => Must(all, (string)e.Attribute("ID"))).ToList(); foreach (var p in pages) p.Remove(); foreach (var p in pages) section.Add(p); all.Save(file); }
        public void OpenHierarchy(string path, string rel, out string id, int type) {
            var all = Load(); var parent = Must(all, rel); string name = path.EndsWith(".one") ? path.Substring(0, path.Length - 4) : path;
            XName kind = N + (type == 3 ? "Section" : "SectionGroup");
            var found = parent.Elements(kind).FirstOrDefault(e => (string)e.Attribute("name") == name);
            if (found == null) { found = new XElement(kind, new XAttribute("ID", "{" + Guid.NewGuid() + "}"), new XAttribute("name", name)); parent.Add(found); all.Save(file); }
            id = (string)found.Attribute("ID"); }
        public void DeleteHierarchy(string id, DateTime d, bool p) { var all = Load(); Must(all, id).Remove(); all.Save(file); }
        public void CreateNewPage(string section, out string page, int style) { var all = Load(); page = "{" + Guid.NewGuid() + "}";
            Must(all, section).Add(new XElement(N + "Page", new XAttribute("ID", page), new XAttribute("name", "Untitled page"), new XAttribute("lastModifiedTime", "t1"),
                new XElement(N + "Title", new XElement(N + "OE", new XElement(N + "T", new XCData("")))))); all.Save(file); }
        public void CloseNotebook(string n, bool f) { } public void GetHierarchyParent(string i, out string p) { p = ""; }
        public void GetPageContent(string page, out string xml, int info, int schema) { xml = new XElement(Must(Load(), page)).ToString(); }
        public void UpdatePageContent(string xml, DateTime d, int schema, bool force) { var all = Load(); var fresh = XElement.Parse(xml);
            if (Environment.GetEnvironmentVariable("FAKE_REJECT") == "background" && fresh.Elements(N + "Image").Any(e => e.Attribute("backgroundImage") != null)
                || Environment.GetEnvironmentVariable("FAKE_REJECT") == "all") throw new System.Runtime.InteropServices.COMException("The XML is invalid.", unchecked((int)0x80042001));
            var page = Must(all, (string)fresh.Attribute("ID"));
            foreach (var e in fresh.Elements().ToList()) {
                var id = (string)e.Attribute("objectID");
                var old = e.Name == N + "Title" ? page.Element(N + "Title") : id == null ? null : page.Elements().FirstOrDefault(x => (string)x.Attribute("objectID") == id);
                if (id == null && e.Name != N + "Title") e.SetAttributeValue("objectID", "{" + Guid.NewGuid() + "}");
                if (old != null) old.ReplaceWith(e); else page.Add(new XElement(e)); }
            page.SetAttributeValue("name", (string)page.Element(N + "Title")); Touch(page); all.Save(file); }
        static void Touch(XElement page) { page.SetAttributeValue("lastModifiedTime", Guid.NewGuid().ToString()); }
        public void GetBinaryPageContent(string p, string c, out string d) { d = ""; }
        public void DeletePageContent(string page, string item, DateTime d, bool f) { var all = Load(); var p = Must(all, page);
            var e = p.Elements().FirstOrDefault(x => (string)x.Attribute("objectID") == item); if (e == null) throw new System.Runtime.InteropServices.COMException("No such object.", unchecked((int)0x80042014));
            e.Remove(); Touch(p); all.Save(file); }
    }
}
