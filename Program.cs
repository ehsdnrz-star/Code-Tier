using System;
using System.IO;
using System.Text.Json;
using System.Text.Json.Serialization;
using System.Threading.Tasks;
using Fraxiinus.Rofl.Extract.Data;

namespace RoflParser
{
    /// <summary>
    /// .rofl 파일을 읽어서 메타데이터를 JSON으로 출력
    /// 사용법: rofl_parser.exe "C:\path\to\replay.rofl"
    /// </summary>
    class Program
    {
        static async Task<int> Main(string[] args)
        {
            // 한글 출력을 위한 UTF-8 인코딩 설정
            Console.OutputEncoding = System.Text.Encoding.UTF8;

            if (args.Length == 0)
            {
                Console.Error.WriteLine("Usage: rofl_parser.exe <replay_file_path>");
                return 1;
            }

            string filePath = args[0];

            if (!File.Exists(filePath))
            {
                Console.Error.WriteLine($"File not found: {filePath}");
                return 2;
            }

            try
            {
                var options = new ReplayReaderOptions();
                var result = await ReplayReader.ReadReplayAsync(filePath, options);

                if (result?.Result == null)
                {
                    Console.Error.WriteLine("Failed to parse replay");
                    return 3;
                }

                var jsonOptions = new JsonSerializerOptions
                {
                    WriteIndented = false,
                    Encoder = System.Text.Encodings.Web.JavaScriptEncoder.UnsafeRelaxedJsonEscaping,
                    IncludeFields = true,
                    ReferenceHandler = ReferenceHandler.IgnoreCycles
                };

                string jsonOutput = JsonSerializer.Serialize(
                    result.Result,
                    result.Result.GetType(),
                    jsonOptions
                );
                Console.WriteLine(jsonOutput);
                return 0;
            }
            catch (Exception ex)
            {
                Console.Error.WriteLine($"Error: {ex.Message}");
                if (ex.InnerException != null)
                {
                    Console.Error.WriteLine($"Inner: {ex.InnerException.Message}");
                }
                return 5;
            }
        }
    }
}
