using System;
using System.IO;
using System.Threading.Tasks;
using Windows.Foundation;
using Windows.Storage.Streams;
using System.Linq;
using System.Text;
using System.Web.Script.Serialization;
using Windows.Globalization;
using Windows.Graphics.Imaging;
using Windows.Media.Ocr;

// One engine for the lifetime of the pipe. No files or PowerShell host.
internal static class WinRTOcrWorker
{
    public sealed class Request
    {
        public string[] images { get; set; }
        public string image { get; set; }
    }

    // The system ships split WinMD files. Await the ABI directly so building
    // does not require the Windows SDK combined Windows.winmd.
    static T Wait<T>(IAsyncOperation<T> operation)
    {
        var done = new TaskCompletionSource<AsyncStatus>();
        try
        {
            operation.Completed = (sender, status) => done.SetResult(status);
            done.Task.Wait();
            return operation.GetResults();
        }
        finally { operation.Close(); }
    }

    static string[] ReadLines(OcrEngine engine, string encoded)
    {
        using (var stream = new InMemoryRandomAccessStream())
        {
            using (var writer = new DataWriter(stream))
            {
                writer.WriteBytes(Convert.FromBase64String(encoded));
                Wait<uint>(writer.StoreAsync());
                writer.DetachStream();
            }
            stream.Seek(0);
            var decoder = Wait(BitmapDecoder.CreateAsync(stream));
            using (var bitmap = Wait(decoder.GetSoftwareBitmapAsync()))
            {
                var result = Wait(engine.RecognizeAsync(bitmap));
                return result.Lines.Select(line => line.Text).ToArray();
            }
        }
    }

    static object Recognize(OcrEngine engine, Request request)
    {
        if (request.images != null)
        {
            // The scanner expects one string per crop, including empty crops.
            var texts = request.images.Select(s => String.Join("\n", ReadLines(engine, s))).ToArray();
            return new { texts };
        }
        var lines = ReadLines(engine, request.image);
        return new { text = String.Join("\n", lines), lines };
    }

    [MTAThread]
    static int Main()
    {
        var utf8 = new UTF8Encoding(false);
        using (var input = new StreamReader(Console.OpenStandardInput(), utf8))
        using (var output = new StreamWriter(Console.OpenStandardOutput(), utf8) { AutoFlush = true })
        {
            var json = new JavaScriptSerializer { MaxJsonLength = 32 << 20 };
            OcrEngine engine;
            try
            {
                engine = OcrEngine.TryCreateFromLanguage(new Language("zh-Hans-CN"));
                if (engine == null) throw new InvalidOperationException("WinRT zh-Hans-CN OCR unavailable");
            }
            catch (Exception ex)
            {
                output.WriteLine(json.Serialize(new { error = ex.Message }));
                return 1;
            }
            output.WriteLine("{\"ready\":true}");
            string line;
            while ((line = input.ReadLine()) != null)
            {
                try
                {
                    output.WriteLine(json.Serialize(Recognize(engine, json.Deserialize<Request>(line))));
                }
                catch (Exception ex)
                {
                    output.WriteLine(json.Serialize(new { error = ex.Message }));
                }
            }
        }
        return 0;
    }
}
