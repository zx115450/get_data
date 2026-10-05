using System;
using System.Diagnostics;
using System.IO;
using System.IO.Compression;
using System.Reflection;
using System.Text;
using System.Windows.Forms;

internal static class SetupStub
{
    private const string Marker = "GETDATA_PAYLOAD_V1";

    [STAThread]
    private static int Main(string[] args)
    {
        bool silent = false;
        string destOverride = null;
        foreach (string arg in args)
        {
            if (string.Equals(arg, "/S", StringComparison.OrdinalIgnoreCase))
                silent = true;
            else if (arg.StartsWith("/D=", StringComparison.OrdinalIgnoreCase))
                destOverride = arg.Substring(3).Trim('"');
        }

        string dest = destOverride;
        if (string.IsNullOrEmpty(dest))
        {
            dest = Path.Combine(
                Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                "ACM\u51fa\u6570\u636e");
        }

        if (!silent)
        {
            DialogResult ok = MessageBox.Show(
                "\u5c06\u628a ACM\u51fa\u6570\u636e \u5b89\u88c5\u5230\uff1a\r\n" + dest
                + "\r\n\r\n\u5df2\u6709\u7684 .env\u3001\u9898\u76ee\u548c\u4efb\u52a1\u4f1a\u4fdd\u7559\u3002",
                "ACM\u51fa\u6570\u636e",
                MessageBoxButtons.OKCancel,
                MessageBoxIcon.Information);
            if (ok != DialogResult.OK)
                return 1;
        }

        try
        {
            Extract(dest);
            CreateShortcut(
                Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory), "ACM\u51fa\u6570\u636e.lnk"),
                Path.Combine(dest, "ACM\u51fa\u6570\u636e.exe"),
                dest);
            string programs = Environment.GetFolderPath(Environment.SpecialFolder.Programs);
            CreateShortcut(
                Path.Combine(programs, "ACM\u51fa\u6570\u636e.lnk"),
                Path.Combine(dest, "ACM\u51fa\u6570\u636e.exe"),
                dest);
        }
        catch (Exception ex)
        {
            MessageBox.Show(ex.Message, "ACM\u51fa\u6570\u636e", MessageBoxButtons.OK, MessageBoxIcon.Error);
            return 1;
        }

        if (!silent)
        {
            DialogResult run = MessageBox.Show(
                "\u5b89\u88c5\u5b8c\u6210\u3002\r\n\u8bf7\u7528\u8bb0\u4e8b\u672c\u6253\u5f00\u5b89\u88c5\u76ee\u5f55\u91cc\u7684 .env\uff0c\u586b\u5165 LLM_API_KEY\u3002\r\n\u751f\u6210\u6570\u636e\u8fd8\u9700\u8981\u672c\u673a\u80fd\u8fd0\u884c g++\u3002\r\n\r\n\u662f\u5426\u7acb\u5373\u542f\u52a8\uff1f",
                "ACM\u51fa\u6570\u636e",
                MessageBoxButtons.YesNo,
                MessageBoxIcon.Information);
            if (run == DialogResult.Yes)
            {
                Process.Start(new ProcessStartInfo
                {
                    FileName = Path.Combine(dest, "ACM\u51fa\u6570\u636e.exe"),
                    WorkingDirectory = dest,
                    UseShellExecute = true
                });
            }
        }
        return 0;
    }

    private static void Extract(string dest)
    {
        string self = Assembly.GetExecutingAssembly().Location;
        byte[] marker = Encoding.ASCII.GetBytes(Marker);
        long zipOffset;
        long zipLength;
        using (FileStream fs = File.OpenRead(self))
        {
            if (fs.Length < marker.Length + 8)
                throw new InvalidDataException("\u5b89\u88c5\u5305\u635f\u574f\uff1a\u627e\u4e0d\u5230\u6570\u636e\u3002");
            fs.Seek(fs.Length - marker.Length - 8, SeekOrigin.Begin);
            byte[] got = new byte[marker.Length];
            ReadExact(fs, got, got.Length);
            for (int i = 0; i < marker.Length; i++)
            {
                if (got[i] != marker[i])
                    throw new InvalidDataException("\u5b89\u88c5\u5305\u635f\u574f\uff1a\u6807\u8bb0\u4e0d\u5339\u914d\u3002");
            }
            byte[] off = new byte[8];
            ReadExact(fs, off, 8);
            zipOffset = BitConverter.ToInt64(off, 0);
            zipLength = fs.Length - marker.Length - 8 - zipOffset;
            if (zipOffset < 0 || zipLength <= 0)
                throw new InvalidDataException("\u5b89\u88c5\u5305\u635f\u574f\uff1a\u957f\u5ea6\u65e0\u6548\u3002");
        }

        Directory.CreateDirectory(dest);
        string tmp = Path.Combine(Path.GetTempPath(), "acm-setup-" + Guid.NewGuid().ToString("N") + ".zip");
        try
        {
            using (FileStream fs = File.OpenRead(self))
            using (FileStream tmpOut = File.Create(tmp))
            {
                fs.Seek(zipOffset, SeekOrigin.Begin);
                byte[] buf = new byte[1024 * 128];
                long left = zipLength;
                while (left > 0)
                {
                    int want = buf.Length;
                    if (want > left)
                        want = (int)left;
                    int n = fs.Read(buf, 0, want);
                    if (n <= 0)
                        break;
                    tmpOut.Write(buf, 0, n);
                    left -= n;
                }
            }
            using (ZipArchive zip = ZipFile.OpenRead(tmp))
            {
                string root = Path.GetFullPath(dest);
                string rootPrefix = root.TrimEnd(Path.DirectorySeparatorChar) + Path.DirectorySeparatorChar;
                foreach (ZipArchiveEntry entry in zip.Entries)
                {
                    string name = entry.FullName.Replace('/', Path.DirectorySeparatorChar);
                    if (string.IsNullOrEmpty(name))
                        continue;
                    string full = Path.GetFullPath(Path.Combine(dest, name));
                    if (!full.StartsWith(rootPrefix, StringComparison.OrdinalIgnoreCase)
                        && !string.Equals(full, root, StringComparison.OrdinalIgnoreCase))
                        continue;
                    if (string.IsNullOrEmpty(entry.Name))
                    {
                        Directory.CreateDirectory(full);
                        continue;
                    }
                    string parent = Path.GetDirectoryName(full);
                    if (!string.IsNullOrEmpty(parent))
                        Directory.CreateDirectory(parent);
                    entry.ExtractToFile(full, true);
                }
            }
        }
        finally
        {
            if (File.Exists(tmp))
                File.Delete(tmp);
        }
    }

    private static void ReadExact(Stream stream, byte[] buf, int count)
    {
        int off = 0;
        while (off < count)
        {
            int n = stream.Read(buf, off, count - off);
            if (n <= 0)
                throw new EndOfStreamException();
            off += n;
        }
    }

    private static void CreateShortcut(string linkPath, string target, string workDir)
    {
        Type shellType = Type.GetTypeFromProgID("WScript.Shell");
        object shell = Activator.CreateInstance(shellType);
        object shortcut = shellType.InvokeMember(
            "CreateShortcut", BindingFlagsInvoke, null, shell, new object[] { linkPath });
        Type scType = shortcut.GetType();
        scType.InvokeMember("TargetPath", BindingFlagsSet, null, shortcut, new object[] { target });
        scType.InvokeMember("WorkingDirectory", BindingFlagsSet, null, shortcut, new object[] { workDir });
        scType.InvokeMember("Save", BindingFlagsInvoke, null, shortcut, null);
    }

    private const System.Reflection.BindingFlags BindingFlagsInvoke =
        System.Reflection.BindingFlags.InvokeMethod | System.Reflection.BindingFlags.Public | System.Reflection.BindingFlags.Instance;
    private const System.Reflection.BindingFlags BindingFlagsSet =
        System.Reflection.BindingFlags.SetProperty | System.Reflection.BindingFlags.Public | System.Reflection.BindingFlags.Instance;
}
