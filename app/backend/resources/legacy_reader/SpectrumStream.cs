// Windows ships the x86 Jet provider with the .NET Framework. This helper runs
// in its own 32-bit process and only receives a private copy of the Access file.
using System;
using System.Collections.Generic;
using System.Data;
using System.Data.OleDb;
using System.Globalization;
using System.IO;
using System.Security.Cryptography;
using System.Text;
using System.Web.Script.Serialization;

internal static class SpectrumStream
{
    private const string Provider = "Microsoft.Jet.OLEDB.4.0";
    private static readonly JavaScriptSerializer Json = new JavaScriptSerializer();

    private static object Scalar(object value)
    {
        if (value == null || value is DBNull) return null;
        if (value is DateTime) return ((DateTime)value).ToString("o", CultureInfo.InvariantCulture);
        if (value is bool || value is string) return value;
        if (value is IFormattable)
            return new { kind = "number", value = ((IFormattable)value).ToString(null, CultureInfo.InvariantCulture) };
        return value.ToString();
    }

    // A single append-only file avoids opening and deleting two files per band.
    // The digest still covers exactly one original field, including empty fields.
    private static object Blob(OleDbDataReader row, int column, Stream output, byte[] buffer, SHA256 sha)
    {
        long length = row.GetBytes(column, 0, null, 0, 0);
        long start = output.Position;
        sha.Initialize();
        for (long offset = 0; offset < length; )
        {
            int wanted = (int)Math.Min(buffer.Length, length - offset);
            int read = (int)row.GetBytes(column, offset, buffer, 0, wanted);
            if (read <= 0 || read > wanted) throw new EndOfStreamException(row.GetName(column));
            output.Write(buffer, 0, read);
            sha.TransformBlock(buffer, 0, read, null, 0);
            offset += read;
        }
        sha.TransformFinalBlock(buffer, 0, 0);
        return new {
            kind = "blob_slice", offset = start, byte_length = length,
            sha256 = BitConverter.ToString(sha.Hash).Replace("-", "").ToLowerInvariant()
        };
    }

    private static int ReadTable(OleDbConnection connection, string name, TextWriter rows,
                                 Stream data, byte[] buffer, SHA256 sha, bool firstOnly)
    {
        using (var command = connection.CreateCommand())
        {
            command.CommandText = "SELECT * FROM [" + name.Replace("]", "]]") + "]";
            using (var reader = command.ExecuteReader(CommandBehavior.SequentialAccess))
            {
                var columns = new string[reader.FieldCount];
                var binary = new bool[columns.Length];
                for (int i = 0; i < columns.Length; i++)
                {
                    columns[i] = reader.GetName(i);
                    binary[i] = reader.GetFieldType(i) == typeof(byte[]);
                }
                int index = 0;
                while (reader.Read())
                {
                    var values = new Dictionary<string, object>(columns.Length);
                    for (int i = 0; i < columns.Length; i++)
                        values.Add(columns[i], binary[i] && !reader.IsDBNull(i)
                            ? Blob(reader, i, data, buffer, sha) : Scalar(reader.GetValue(i)));
                    rows.WriteLine(Json.Serialize(new { table = name, row_index = index++, values = values }));
                    if (firstOnly) break;
                }
                return index;
            }
        }
    }

    public static int Main(string[] args)
    {
        Console.OutputEncoding = new UTF8Encoding(false);
        bool preview = args.Length == 3 && args[2] == "--first";
        if ((!preview && args.Length != 2) || IntPtr.Size != 4) return 2;
        try
        {
            var settings = new OleDbConnectionStringBuilder { Provider = Provider, DataSource = args[0] };
            settings["Mode"] = "Read";
            var counts = new SortedDictionary<string, int>(StringComparer.OrdinalIgnoreCase);
            var buffer = new byte[1024 * 1024];
            using (var db = new OleDbConnection(settings.ConnectionString))
            using (var rows = new StreamWriter(Path.Combine(args[1], "rows.jsonl"), false, new UTF8Encoding(false)))
            using (var data = new FileStream(Path.Combine(args[1], "blobs.bin"), FileMode.CreateNew,
                                              FileAccess.Write, FileShare.None, 65536, FileOptions.SequentialScan))
            using (var sha = new SHA256Cng())
            {
                db.Open();
                var schema = db.GetOleDbSchemaTable(OleDbSchemaGuid.Tables, new object[] { null, null, null, "TABLE" });
                foreach (DataRow row in schema.Select("", "TABLE_NAME"))
                {
                    var name = (string)row["TABLE_NAME"];
                    if (name.StartsWith("MSys", StringComparison.OrdinalIgnoreCase)) continue;
                    if (preview)
                    {
                        switch (name.ToUpperInvariant())
                        {
                            case "LAYOUT": case "MTD_BURN": case "IGNITION": case "BURN": case "CCD_BAND": break;
                            default: continue;
                        }
                    }
                    counts.Add(name, ReadTable(db, name, rows, data, buffer, sha, preview));
                }
            }
            Console.WriteLine(Json.Serialize(new {
                format_version = 3, provider = Provider, mode = "Read", process_bits = IntPtr.Size * 8,
                file = Path.GetFileName(args[0]), rows_file = "rows.jsonl", table_counts = counts
            }));
            return 0;
        }
        catch (Exception error)
        {
            Console.Error.WriteLine(error.Message);
            return 1;
        }
    }
}
