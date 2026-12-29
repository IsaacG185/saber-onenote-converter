// Talks to the OneNote program on this computer, and converts ink to and from
// the format it uses (ISF). Python starts it and sends one request per line:
//     command TAB argument TAB argument ...      (arguments are base64 UTF-8)
// and gets one line back: "OK" or "ERR", then base64 values.
//
// It is compiled with the C# compiler that is part of Windows, so it sticks to
// C# 5. OneNote can't be called through late binding, which is why its
// interface is declared here, with every method in its exact place.

using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.IO.Compression;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;
using System.Windows;
using System.Windows.Ink;
using System.Windows.Input;
using System.Windows.Media;

namespace Saber2OneNote
{
    [ComImport, Guid("452AC71A-B655-4967-A208-A4CC39DD7949"),
     InterfaceType(ComInterfaceType.InterfaceIsDual)]
    public interface IOneNote
    {
        void GetHierarchy(string start, int scope, out string xml, int schema);
        void UpdateHierarchy(string xml, int schema);
        void OpenHierarchy(string path, string relativeTo, out string id, int createType);
        void DeleteHierarchy(string id, DateTime expected, bool permanently);
        void CreateNewPage(string section, out string page, int style);
        void CloseNotebook(string notebook, bool force);
        void GetHierarchyParent(string id, out string parent);
        void GetPageContent(string page, out string xml, int info, int schema);
        void UpdatePageContent(string xml, DateTime expected, int schema, bool force);
        void GetBinaryPageContent(string page, string callback, out string data);
        void DeletePageContent(string page, string item, DateTime expected, bool force);
    }

    static partial class Bridge
    {
        const int Schema2013 = 2;
        static readonly CultureInfo Invariant = CultureInfo.InvariantCulture;
        static IOneNote oneNote;

        [STAThread]
        static int Main()
        {
            var input = new StreamReader(Console.OpenStandardInput(), Encoding.ASCII, false, 65536);
            var output = new StreamWriter(Console.OpenStandardOutput(), new ASCIIEncoding(), 65536);
            string line;
            while ((line = input.ReadLine()) != null)
            {
                string reply;
                try
                {
                    string[] parts = line.Split('\t');
                    var arguments = new string[parts.Length - 1];
                    for (int i = 1; i < parts.Length; i++) arguments[i - 1] = Decode(parts[i]);
                    var values = new List<string>(Run(parts[0], arguments));
                    reply = "OK";
                    foreach (string value in values) reply += "\t" + Encode(value);
                }
                catch (Exception e)
                {
                    reply = "ERR\t" + Encode("0x" + Marshal.GetHRForException(e).ToString("X8"))
                        + "\t" + Encode(e.Message);
                }
                output.Write(reply + "\n");
                output.Flush();
            }
            // While somebody holds on to it, OneNote can't close completely.
            if (oneNote != null && Marshal.IsComObject(oneNote)) Marshal.FinalReleaseComObject(oneNote);
            return 0;
        }

        static string Encode(string text) { return Convert.ToBase64String(Encoding.UTF8.GetBytes(text ?? "")); }
        static string Decode(string text) { return Encoding.UTF8.GetString(Convert.FromBase64String(text)); }

        static string[] Run(string command, string[] a)
        {
            string result = "";
            switch (command)
            {
                case "hierarchy":
                    Call(delegate(IOneNote o) { o.GetHierarchy(a[0], int.Parse(a[1]), out result, Schema2013); });
                    break;
                case "open":
                    Call(delegate(IOneNote o) { o.OpenHierarchy(a[0], a[1], out result, int.Parse(a[2])); });
                    break;
                case "newpage":
                    Call(delegate(IOneNote o) { o.CreateNewPage(a[0], out result, 1); });
                    break;
                case "getpage":
                    Call(delegate(IOneNote o) { o.GetPageContent(a[0], out result, 1, Schema2013); });
                    break;
                case "update":
                    Call(delegate(IOneNote o) { o.UpdatePageContent(a[0], DateTime.MinValue, Schema2013, false); });
                    break;
                case "delete":
                    Call(delegate(IOneNote o) { o.DeleteHierarchy(a[0], DateTime.MinValue, false); });
                    break;
                case "deletecontent":
                    Call(delegate(IOneNote o) { o.DeletePageContent(a[0], a[1], DateTime.MinValue, false); });
                    break;
                case "running":
                    result = System.Diagnostics.Process.GetProcessesByName("ONENOTE").Length > 0 ? "1" : "0";
                    break;
                case "ink": return new[] { WriteInk(a[0]), };
                case "readink":
                    // Several drawings at once; one that can't be read must not spoil the rest.
                    var texts = new string[a.Length];
                    for (int i = 0; i < a.Length; i++)
                    {
                        try { texts[i] = "+" + ReadInk(a[i]); }
                        catch (Exception e) { texts[i] = "-" + e.Message; }
                    }
                    return texts;
                case "arrange":
                    Call(delegate(IOneNote o) { o.UpdateHierarchy(a[0], Schema2013); });
                    break;
                default: throw new ArgumentException("unknown command " + command);
            }
            return new[] { result };
        }

        // --- OneNote ---

        static void Call(Action<IOneNote> action)
        {
            for (int attempt = 1; ; attempt++)
            {
                try
                {
                    if (oneNote == null) oneNote = Connect();
                    action(oneNote);
                    return;
                }
                catch (COMException e)
                {
                    uint code = (uint)e.ErrorCode;
                    // Busy, asked to try later, or still starting.
                    bool busy = code == 0x80010001 || code == 0x8001010A || code == 0x80080005;
                    // OneNote was closed: connect again.
                    bool gone = code == 0x800706BA || code == 0x80010108 || code == 0x800706BE;
                    if (gone) oneNote = null;
                    if (!(busy || gone) || attempt >= 8) throw;
                    Thread.Sleep(250 * attempt);
                }
            }
        }

#if !FAKE
        static IOneNote Connect()
        {
            Type type = Type.GetTypeFromProgID("OneNote.Application");
            if (type == null) throw new InvalidOperationException("The OneNote program isn't installed.");
            return (IOneNote)Activator.CreateInstance(type);
        }
#endif

        // --- ink ---
        // One stroke per line: width R G B A highlighter ignorePressure x y p x y p ...
        // in 1/96 inch. A line "-" starts the next drawing.

        static string WriteInk(string text)
        {
            var result = new StringBuilder();
            var strokes = new StrokeCollection();
            foreach (string line in (text + "\n-").Split('\n'))
            {
                if (line.Trim() != "-") { if (line.Length > 0) strokes.Add(ParseStroke(line)); continue; }
                if (strokes.Count == 0) continue;
                Rect box = strokes.GetBounds();
                var move = Matrix.Identity;
                move.Translate(-box.X, -box.Y);
                strokes.Transform(move, false);
                using (var stream = new MemoryStream())
                {
                    strokes.Save(stream, true);
                    result.Append(Numbers(box.X, box.Y, box.Width, box.Height));
                    result.Append(' ').Append(Convert.ToBase64String(stream.ToArray())).Append('\n');
                }
                strokes = new StrokeCollection();
            }
            return result.ToString();
        }

        static Stroke ParseStroke(string line)
        {
            string[] n = line.Split(' ');
            var points = new StylusPointCollection();
            for (int i = 7; i + 2 < n.Length; i += 3)
                points.Add(new StylusPoint(Number(n[i]), Number(n[i + 1]), (float)Number(n[i + 2])));
            var look = new DrawingAttributes();
            look.Width = look.Height = Math.Max(0.1, Number(n[0]));
            look.Color = Color.FromArgb(byte.Parse(n[4]), byte.Parse(n[1]), byte.Parse(n[2]), byte.Parse(n[3]));
            look.IsHighlighter = n[5] == "1";
            look.IgnorePressure = n[6] == "1";
            look.StylusTip = StylusTip.Ellipse;
            look.FitToCurve = false;
            return new Stroke(points, look);
        }

        static string ReadInk(string data)
        {
            StrokeCollection strokes = Load(Convert.FromBase64String(data));
            var result = new StringBuilder();
            if (strokes.Count == 0) return "";
            Rect box = strokes.GetBounds();
            result.Append(Numbers(box.X, box.Y, box.Width, box.Height)).Append('\n');
            foreach (Stroke stroke in strokes)
            {
                DrawingAttributes look = stroke.DrawingAttributes;
                Color c = look.Color;
                result.Append(Numbers(Math.Max(look.Width, look.Height), c.R, c.G, c.B, c.A));
                result.Append(look.IsHighlighter ? " 1" : " 0").Append(look.IgnorePressure ? " 1" : " 0");
                StylusPointCollection points = look.FitToCurve ? stroke.GetBezierStylusPoints() : stroke.StylusPoints;
                foreach (StylusPoint p in points)
                    result.Append(' ').Append(Numbers(p.X, p.Y, p.PressureFactor));
                result.Append('\n');
            }
            return result.ToString();
        }

        static StrokeCollection Load(byte[] data)
        {
            try { return new StrokeCollection(new MemoryStream(data)); }
            catch (Exception)
            {
                // OneNote sometimes keeps ink zlib-compressed behind a zero byte.
                for (int start = 0; start < Math.Min(4, data.Length - 2); start++)
                {
                    if (data[start] != 0x78) continue;
                    try
                    {
                        var plain = new MemoryStream();
                        using (var packed = new MemoryStream(data, start + 2, data.Length - start - 2))
                        using (var unpack = new DeflateStream(packed, CompressionMode.Decompress))
                            unpack.CopyTo(plain);
                        plain.Position = 0;
                        return new StrokeCollection(plain);
                    }
                    catch (Exception) { }
                }
                throw;
            }
        }

        static double Number(string text) { return double.Parse(text, NumberStyles.Float, Invariant); }

        static string Numbers(params double[] values)
        {
            var parts = new string[values.Length];
            for (int i = 0; i < values.Length; i++) parts[i] = Math.Round(values[i], 4).ToString("0.####", Invariant);
            return string.Join(" ", parts);
        }
    }
}
