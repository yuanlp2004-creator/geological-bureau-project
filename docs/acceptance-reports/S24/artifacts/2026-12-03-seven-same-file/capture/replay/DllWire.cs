using System;
using System.Runtime.InteropServices;

internal static class DllWire
{
    [DllImport("PCOMM.DLL")] private static extern int sio_open(int port);
    [DllImport("PCOMM.DLL")] private static extern int sio_close(int port);
    [DllImport("PCOMM.DLL")] private static extern int sio_ioctl(int port, int baud, int mode);
    [DllImport("PCOMM.DLL")] private static extern int sio_flush(int port, int mode);
    [DllImport("PCOMM.DLL")] private static extern int sio_write(int port, byte[] command, int size);
    [DllImport("PCOMM.DLL")] private static extern int sio_read(int port, [Out] byte[] data, int size);

    public static int Main()
    {
        const int port = 1;
        if (sio_open(port) != 0 || sio_ioctl(port, 0x12, 7) != 0) return 1;
        Console.WriteLine("READY");
        try
        {
            string line;
            while ((line = Console.ReadLine()) != null)
            {
                if (line == "EXIT") return 0;
                if (line == "READ")
                {
                    var transfer = new byte[24579];
                    int received = sio_read(port, transfer, transfer.Length);
                    Console.WriteLine(received == transfer.Length ? Convert.ToBase64String(transfer) : "E" + received);
                }
                else if (line.StartsWith("FLUSH ", StringComparison.Ordinal))
                    Console.WriteLine(sio_flush(port, Int32.Parse(line.Substring(6))));
                else if (line.StartsWith("WRITE ", StringComparison.Ordinal))
                {
                    byte[] data = Convert.FromBase64String(line.Substring(6));
                    Console.WriteLine(sio_write(port, data, data.Length));
                }
                else return 2;
            }
            return 0;
        }
        finally { sio_close(port); }
    }
}
