// Sign an AutoDungeon release file (ECDSA P-256 / SHA-256, P1363 r||s).
//   sign <file> <version> <key.pem> <out.sig>
// out.sig = 4 lines: MAGIC / version / sha256 hex / base64 signature of "MAGIC\nversion\nhash"
// Either private key works. Never commit one; the public keys are in bpsr_runner/signature.py.
using System.Security.Cryptography;
using System.Text;

const string Magic = "BPSR-AUTODUNGEON-UPDATE";
(string X, string Y)[] pubs =
{
    ("053c624cdc6f23395073581be4ee20a71308bfc72eb9a6463b96311354853db0", "9da1030396d873af7c22dffeef55145633262a11c656f40d39b7e14a23262bf8"),
    ("567a9c390a09255e43e8819470e5aea0bb28ac40e7364d041cac2f87107dce1b", "71c3abbf6440084e0c82d9e73622c02cff7f6a293a974954ae73623f258dc2d3"),
};

if (args.Length < 4) { Console.WriteLine("sign <file> <version> <key.pem> <out.sig>"); return 1; }
byte[] bin = File.ReadAllBytes(args[0]);
string ver = args[1];
string hash = Convert.ToHexString(SHA256.HashData(bin)).ToLowerInvariant();
byte[] msg = Encoding.UTF8.GetBytes(Magic + "\n" + ver + "\n" + hash);

using var key = ECDsa.Create();
key.ImportFromPem(File.ReadAllText(args[2]));
byte[] sig = key.SignData(msg, HashAlgorithmName.SHA256, DSASignatureFormat.IeeeP1363FixedFieldConcatenation);

bool known = pubs.Any(p =>
{
    using var pub = ECDsa.Create(new ECParameters
    {
        Curve = ECCurve.NamedCurves.nistP256,
        Q = new ECPoint { X = Convert.FromHexString(p.X), Y = Convert.FromHexString(p.Y) }
    });
    return pub.VerifyData(msg, sig, HashAlgorithmName.SHA256);
});
if (!known) { Console.WriteLine("key does not match any public key"); return 2; }

File.WriteAllText(args[3], Magic + "\n" + ver + "\n" + hash + "\n" + Convert.ToBase64String(sig) + "\n", new UTF8Encoding(false));
Console.WriteLine($"ok {ver} {hash}");
return 0;
