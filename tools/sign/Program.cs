// Sign an AutoDungeon release file with the toolkit signing key (ECDSA P-256 / SHA-256, P1363 r||s).
//   sign <file> <version> <key.pem> <out.sig>
// out.sig = 4 lines: MAGIC / version / sha256 hex / base64 signature of "MAGIC\nversion\nhash"
// The private key never leaves this PC; the public key is in bpsr_runner/updater.py.
using System.Security.Cryptography;
using System.Text;

const string Magic = "BPSR-AUTODUNGEON-UPDATE";
const string PubX = "053c624cdc6f23395073581be4ee20a71308bfc72eb9a6463b96311354853db0";
const string PubY = "9da1030396d873af7c22dffeef55145633262a11c656f40d39b7e14a23262bf8";

if (args.Length < 4) { Console.WriteLine("sign <file> <version> <key.pem> <out.sig>"); return 1; }
byte[] bin = File.ReadAllBytes(args[0]);
string ver = args[1];
string hash = Convert.ToHexString(SHA256.HashData(bin)).ToLowerInvariant();
byte[] msg = Encoding.UTF8.GetBytes(Magic + "\n" + ver + "\n" + hash);

using var key = ECDsa.Create();
key.ImportFromPem(File.ReadAllText(args[2]));
byte[] sig = key.SignData(msg, HashAlgorithmName.SHA256, DSASignatureFormat.IeeeP1363FixedFieldConcatenation);

using var pub = ECDsa.Create(new ECParameters
{
    Curve = ECCurve.NamedCurves.nistP256,
    Q = new ECPoint { X = Convert.FromHexString(PubX), Y = Convert.FromHexString(PubY) }
});
if (!pub.VerifyData(msg, sig, HashAlgorithmName.SHA256)) { Console.WriteLine("key does not match the public key"); return 2; }

File.WriteAllText(args[3], Magic + "\n" + ver + "\n" + hash + "\n" + Convert.ToBase64String(sig) + "\n", new UTF8Encoding(false));
Console.WriteLine($"ok {ver} {hash}");
return 0;
