{ Only remove byte-for-byte known runtime files after a successful
  0.2.31-0.2.35 upgrade. Unknown files and user data remain untouched. }
var
  RetirePreviousRuntime: Boolean;

function RuntimeAttributes(Path: String): LongWord;
  external 'GetFileAttributesW@kernel32.dll stdcall';

function CanRetire(Path, Base: String): Boolean;
var
  Attr: LongWord;
begin
  Result := False;
  repeat
    Attr := RuntimeAttributes(Path);
    if (Attr = $FFFFFFFF) or ((Attr and $441400) <> 0) then Exit;
    if CompareText(Path, Base) = 0 then begin
      Result := True;
      Exit;
    end;
    if Length(Path) <= Length(Base) then Exit;
    Path := ExtractFileDir(Path);
  until Path = '';
end;

procedure RetireFile(RelativeName, Digest: String);
var
  Path, Base, Runtime, Folder: String;
begin
  Base := RemoveBackslashUnlessRoot(ExpandConstant('{app}'));
  Runtime := Base + '\_internal';
  Path := Runtime + '\' + RelativeName;
  if not CanRetire(Path, Base) then Exit;
  try
    if CompareText(GetSHA256OfFile(Path), Digest) <> 0 then Exit;
    if not DeleteFile(Path) then begin
      Log('Old component is still in use. Leaving it in place.');
      Exit;
    end;
    Folder := ExtractFileDir(Path);
    while Length(Folder) > Length(Runtime) do begin
      if not RemoveDir(Folder) then Exit;
      Folder := ExtractFileDir(Folder);
    end;
  except
    Log('Could not verify an old component. Leaving it in place.');
  end;
end;

procedure RetireKnownFiles;
begin
  RetireFile('VCRUNTIME140.dll', 'd5e4d9a3e835fa679450145d6a7d94e36573a509317111904d9b3712c30d9066');
  RetireFile('VCRUNTIME140_1.dll', '1f2d41c4aa5db0bc33ebf7b66d72943a817d7ce6cbe880502a9403823633093f');
  RetireFile('_bz2.pyd', 'bc20899412704d79926db39db35f5a3f397a839f915c6cbd4b981aeac9fbb53c');
  RetireFile('_cffi_backend.cp312-win_amd64.pyd', '9af5e4f68a41f26b726f2e9424f9d58a4f5666189f6a48be95f406b257102aec');
  RetireFile('_ctypes.pyd', 'd69905de8ba174778d002da9ff9c2727a375c1da9e315bc9b6546a352202b384');
  RetireFile('_decimal.pyd', '9579f4d5c7caea8bbad3816c7b2bcddf0807bb9aae2a38f001cd5f7983a521a1');
  RetireFile('_elementtree.pyd', 'a8a6f2c41048c842b3db88ca69587bc08b4e6c37c2c914b77c45c4ae23eb07ba');
  RetireFile('_hashlib.pyd', '89ba64678707f259b32e63961624a22af28c3d8ac34948c6d9dd022079964dbe');
  RetireFile('_lzma.pyd', '1a54f72c968c367a72e2cd3e19e8be90d02424720f69de60cebb12eb42f1a3a8');
  RetireFile('_multiprocessing.pyd', '75da3cda1f9d517c1c0abbfc8022cd77d8c690274cba44163d9c75a2a3c75066');
  RetireFile('_queue.pyd', 'd9b975a1e444792e07aacfdc6b52795fbb9db49a7dc940bea4da2dc38eceeeb3');
  RetireFile('_socket.pyd', '485d6766580325ce9067d71fc067332f9314587d63c8bd3115e64aaa0471526d');
  RetireFile('_sqlite3.pyd', '1c8d01ef068d06a399d2e4654aa16d9d95bc0a441fa89c36044dc1830ec64982');
  RetireFile('_ssl.pyd', 'ffe84cfcf0dcbaf764d586709d8c864addf6a603241a2cb19b8540e63e5e3786');
  RetireFile('_uuid.pyd', 'fd7b8ae116701e75b4c88604b11939ed337bebe769cc7be3af75f222beb294a7');
  RetireFile('_wmi.pyd', 'b1b6a0fa001e15b77a10f2fd4d8a19be7572471db2f5cbaa0f5d50303b3fa43a');
  RetireFile('api-ms-win-core-console-l1-1-0.dll', '015bd08815c7b934a8952c3a7578e9ce59f21136e8a880d42bbd414bec2c6058');
  RetireFile('api-ms-win-core-datetime-l1-1-0.dll', '5534812cdbdae94ba45cb216e5eb9af686b853948df54365103555abbbaf9d9a');
  RetireFile('api-ms-win-core-debug-l1-1-0.dll', '837d2b1b2cd03e03fc6ccb050698b6b5763af17c201304872342a5eae9e0a2d2');
  RetireFile('api-ms-win-core-errorhandling-l1-1-0.dll', 'de43b165f568c276c00e95acd454e3092f352a18e95874595f4f4658c06d2ec7');
  RetireFile('api-ms-win-core-fibers-l1-1-0.dll', '3cebc45bf479ad74cfabf2c6bfd4994d7ad639ed1221025981d19cedf9ce0416');
  RetireFile('api-ms-win-core-fibers-l1-1-1.dll', '5ef70308bcca628ce6b0e2856b15b1c7ae340c3f9bbbc4c1071d8c191a34a5c3');
  RetireFile('api-ms-win-core-file-l1-1-0.dll', '250ac829f2617bcac1c6e5b8c4f630462e20765863ba573526a3e11bbfb94a9a');
  RetireFile('api-ms-win-core-file-l1-2-0.dll', 'ae14079a114733f60ce87b92cba42acd8083c2cd67594e53bc37dc0b97a4b465');
  RetireFile('api-ms-win-core-file-l2-1-0.dll', '914bf26a298713119477ea0a8e7bd43171b91344ebe24fb47ad77c49686e3d87');
  RetireFile('api-ms-win-core-handle-l1-1-0.dll', 'ab5489955e371b15f77906c08ec3c7affe2c7a46a08c514ca628768b4478974b');
  RetireFile('api-ms-win-core-heap-l1-1-0.dll', 'c70f9644d8377fa39c5b71f2e9734c1400d7598904fdeb772e8502099982dcb7');
  RetireFile('api-ms-win-core-interlocked-l1-1-0.dll', 'f8129710188e407bb0e6f46d30aeba277d67b947ece5fe09e883fde2323f3ae6');
  RetireFile('api-ms-win-core-kernel32-legacy-l1-1-1.dll', '5200b16cb2ddc61cfc07373a9a84aa85a3ab50806ca96c879c883275832944c1');
  RetireFile('api-ms-win-core-libraryloader-l1-1-0.dll', '48786fb88b001dcd1f63acea903d3ca9cc0b3060d5a325e3f2f3cbc3bfd53166');
  RetireFile('api-ms-win-core-localization-l1-2-0.dll', '9ec3898f7eba91faa28b51616c211a2689e3a13aeef8de6e13cb674e49d689eb');
  RetireFile('api-ms-win-core-memory-l1-1-0.dll', '3a6cbc524c99e1cd80d5368f5601402a37ad602528b1ab628093573ef638eb3b');
  RetireFile('api-ms-win-core-namedpipe-l1-1-0.dll', '97145ef89c44949fcf0f04ac834a8bc7d687ef49ee73ae9fc32f3c11136b7201');
  RetireFile('api-ms-win-core-processenvironment-l1-1-0.dll', '8bc7c10b1851aea644e9c9f381cdb935e091fee6b0be3d3aedc6fffaac96adb7');
  RetireFile('api-ms-win-core-processthreads-l1-1-0.dll', 'd8030b777617c71f0f94564607699dbf7561487d779db9756aed378c5675213f');
  RetireFile('api-ms-win-core-processthreads-l1-1-1.dll', 'f5e676713340f73a03a3d41a6ec9883b431da7d16c7f07bd0a920fb80e6c0753');
  RetireFile('api-ms-win-core-profile-l1-1-0.dll', 'f023d47e44d3eea6b0743580f57e8c6ba81e79d5ebfa7da26250076c647b980e');
  RetireFile('api-ms-win-core-rtlsupport-l1-1-0.dll', '9746d8930704153578a628c010638a5f818ffe5a927e25591b108e256dc6afca');
  RetireFile('api-ms-win-core-string-l1-1-0.dll', '7c53ae24c982d16ffd1bf7f918d115b11b7f30e57bc7feaa18cb9781e4abb926');
  RetireFile('api-ms-win-core-synch-l1-1-0.dll', '56d9d62ca5dba79a6581b8d574a7d8b2a64a5ecb71e47dcf06ed0285708b1859');
  RetireFile('api-ms-win-core-synch-l1-2-0.dll', 'f6482bbec5612c39ecb4822787a333f2b7570f7a5f922a4059be41ba957bb372');
  RetireFile('api-ms-win-core-sysinfo-l1-1-0.dll', '272d02765fdd3582618236c2d309abba069642f9bc1062ede069d0c144e17007');
  RetireFile('api-ms-win-core-sysinfo-l1-2-0.dll', '8a0900788859d0eb51c2f48f50cc6ed376a120b518100fa20e11d7702ccde260');
  RetireFile('api-ms-win-core-timezone-l1-1-0.dll', 'ff35de6c03812b332e140f17dade25c5dd4775156da9eeb1eaae3fddd27236ec');
  RetireFile('api-ms-win-core-util-l1-1-0.dll', '191ef3e98641a57296f19d572d8eb62489470ff1ef6030d136af170c2f835173');
  RetireFile('api-ms-win-crt-conio-l1-1-0.dll', '54ee5ec719a051496ff60aa00dbeaa94b9a7d2cdac27fe9b7317f1a666b6a2aa');
  RetireFile('api-ms-win-crt-convert-l1-1-0.dll', '8b94662429171019fcd63c70bbf2095a075170599704a5e7dcdbe3da13f3a429');
  RetireFile('api-ms-win-crt-environment-l1-1-0.dll', '39e5929593709e8af3bc9e0a75ec1155778d6f4a247f4cdfc58928ad6db88434');
  RetireFile('api-ms-win-crt-filesystem-l1-1-0.dll', '5a8ecebac32edf4e1f3c5c6c1c8ea1a1add6cda4f9c9cb26f752fb295bea6865');
  RetireFile('api-ms-win-crt-heap-l1-1-0.dll', 'c71080cbcb43bf1f8f3e391deb12a582eb0abefc80946f340675a2c616e4feb4');
  RetireFile('api-ms-win-crt-locale-l1-1-0.dll', '6c68648e524187e03c4ad9aaa4a99113c6ee9f29fb39cc0ed93f951975138e63');
  RetireFile('api-ms-win-crt-math-l1-1-0.dll', 'd4fbcccbe29371cbce431e43b2eb4f7ba9a6f04a3d740a071f02457a505e9dc8');
  RetireFile('api-ms-win-crt-process-l1-1-0.dll', '47c1935942e3ac0812e4dcf18c0e265e565f0194a3349111c299712f5565f7ac');
  RetireFile('api-ms-win-crt-runtime-l1-1-0.dll', '72adc1b3677e0814d9c4ebf0964000e84bb2acf67336c8963061665e44f78029');
  RetireFile('api-ms-win-crt-stdio-l1-1-0.dll', '900afc3989673c9bb1a687ed38c192f46db9e6ba6d11a668898a539e7fc23798');
  RetireFile('api-ms-win-crt-string-l1-1-0.dll', 'fcf12466cc12fd3b73611fc0763a5a1f9d44e90349513c34a0c83b0f36421793');
  RetireFile('api-ms-win-crt-time-l1-1-0.dll', '886e57c4a6adb299b38f02945369f590a67da4e79a798359fc60aaa067212d7c');
  RetireFile('api-ms-win-crt-utility-l1-1-0.dll', '5f8f26b216ade615b67a41f6fbbb910972fc6153315a65bb8f09912be50215b1');
  RetireFile('assets\detective.ico', '30be24c8b2f4500a3c8f7e0a501751f003bbaf9f981c6bb2260b67c0c3611f54');
  RetireFile('backports\zstd\_zstd.cp312-win_amd64.pyd', '2b17de3cd86bf73cc8a5ccda51f4bf881679096f01879d65de8909875d2e3194');
  RetireFile('base_library.zip', '03693165d2e23c8f9fd226173a7e9f3b0c927f74f61de67a6c540db2febb5a1a');
  RetireFile('base_library.zip', '64a260cee83424a6e65cd952bd8060c6ffed3bb657f33a9d1162da4dbc52c9e1');
  RetireFile('base_library.zip', '68788159bf4c1f7ef07e89f0eb71fb7494e8a1871961cafc630f19ede1d715a4');
  RetireFile('base_library.zip', '6fcce06081c6c2a3d9033a6dd5c2b097a326da01984bc8b26d1217cd7558fb4d');
  RetireFile('base_library.zip', '93033c326c57216fee167054e768dde4f4c57e006aa98a3c0c739b1294433fae');
  RetireFile('capture\CodexSpeedCapture.exe', 'ed86a0972d1885530f1f47e90acfafb8bc9f999a873fb90db6f440a50c35b899');
  RetireFile('clr_loader\ffi\dlls\amd64\ClrLoader.dll', '07f62bcb1b70320f221ffb2cfc5ce6133815195f3e7cdb8d833222506188c2ac');
  RetireFile('clr_loader\ffi\dlls\x86\ClrLoader.dll', '3128381d133f4ff746add70100cfef713ce2d78f2b12c02ec24ec453c5dfab0d');
  RetireFile('codex-rejected-cas.pem', 'c916ce1b14ed8ca69e9b5c9fab22799a900dd610d6d4ec9b1347f4fd48e53718');
  RetireFile('cryptography-51.0.1.dist-info\INSTALLER', 'ceebae7b8927a3227e5303cf5e0f1f7b34bb542ad7250ac03fbcde36ec2f1508');
  RetireFile('cryptography-51.0.1.dist-info\METADATA', 'ded529ae70bd0d96088af3745376f28a814adf41f465b5ec89d482dc112eed00');
  RetireFile('cryptography-51.0.1.dist-info\RECORD', '556bc9a0f34d74f06f3ab32491ce43d658092661e44d5d9af8bbcfc4c55aa6ef');
  RetireFile('cryptography-51.0.1.dist-info\REQUESTED', 'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855');
  RetireFile('cryptography-51.0.1.dist-info\WHEEL', '0d182eccefc91e425372b5c3c1eb87c8cebab15c0cd3471a05867727fccc9f4c');
  RetireFile('cryptography-51.0.1.dist-info\licenses\LICENSE', '3e0c7c091a948b82533ba98fd7cbb40432d6f1a9acbf85f5922d2f99a93ae6bb');
  RetireFile('cryptography-51.0.1.dist-info\licenses\LICENSE.APACHE', 'aac73b3148f6d1d7111dbca32099f68d26c644c6813ae1e4f05f6579aa2663fe');
  RetireFile('cryptography-51.0.1.dist-info\licenses\LICENSE.BSD', '602c4c7482de6479dd2e9793cda275e5e63d773dacd1eca689232ab7008fb4fb');
  RetireFile('cryptography-51.0.1.dist-info\sboms\cryptography-rust.cyclonedx.json', '07209067e21905b499e4767ae9b5b4e8088dcca66839f41803a02fa5c6f8f079');
  RetireFile('cryptography-51.0.1.dist-info\sboms\sbom.json', '1e43e96d167e985cabccdd7fd6dd5f50b02075a4f9758ef7f4b244d0622e90e1');
  RetireFile('cryptography\hazmat\bindings\_rust.pyd', '2ae1a27cbab160132751b03aea62b83a397ba1c050e17e786204c1061dc3468b');
  RetireFile('libcrypto-3-x64.dll', 'f6bf86756225e997d1e89442da3bf4af0873353c84586dc65d802164684eb8dc');
  RetireFile('libffi-8.dll', '476e0ac14534e86efdb2e6fe644a88f8a8871cdc86e3f678cfd408c9c9616a9c');
  RetireFile('libssl-3-x64.dll', '4594dd214daa6f90b40469ed95b3a55854807048f3d6fe57100251324b1922d5');
  RetireFile('preview\exports\desktop.js.gz', '25a16e9ea5611e199ac2b9a8592798db264b0f251caaa3b3ae03ba70aa600d4b');
  RetireFile('preview\exports\desktop.js.gz', '92188d2e11c2a9ab15e7c2c33ac5d527e2009053723cbd34d937a5e301deb977');
  RetireFile('preview\exports\desktop.js.gz', 'd5f0ffd755b3030cc7ee00bcd5a37ce53c0869cd9738653af36758d8c9cb0835');
  RetireFile('preview\exports\desktop.js.gz', 'e48a5e77a657cac25b7928023e007427c2930367dba4343d377beceedda5359f');
  RetireFile('preview\exports\desktop.js.gz', 'f8a1c618503d1c44dcbfe387036bfb45e484493fcc284dd7c3eaf9ae8f6a348d');
  RetireFile('preview\public\cloud-base.webp', '1d9926e413da821ada9208f955b172294343a76c5132a0659e0e0e649ab26bd5');
  RetireFile('preview\public\cloud-collar.webp', 'd288880458fc83156775357090c07da31d2501a93c59dbb658161e90112a037a');
  RetireFile('preview\public\cloud-detail.webp', '1e61c42648d9f8ed4b517b3202cbee07e03f02211a9a8c33f5912f600c9633dc');
  RetireFile('preview\public\cloud-heads.webp', 'f71459396fc62a241d864ca1750a5caab05b8843f3929122602e6e83fc8c787a');
  RetireFile('preview\public\cloud-parts.webp', '89328a3a70108a5890efe9bc93204ef4aaee2bb3c4bd1ca087f5380c70c2e67f');
  RetireFile('preview\public\detective.png', '968d9e21480f9bb17ef818ca6b66123539f26f9c83411d3fce1a36b2303146db');
  RetireFile('preview\public\dragon.png', '6dbc9d27193d902e8467f34efbd3affb1ca53f3a31b923443f80a7be525d4322');
  RetireFile('preview\public\lens-expressions.webp', 'dd251922cf4a687d73f90b189888e56cce36ce2d0d52a5e73e6224434a942ca2');
  RetireFile('preview\public\lens-frame.webp', '8ef168fd3003facecaa9c0221b0c0a31372044d460461d90388cf928de51b8ca');
  RetireFile('preview\public\monitor.png', '0ddcae56f985ac1ff41b6187fe04e1888cf37cec1c1de8dd1c96ecea0c98069d');
  RetireFile('preview\public\week-cloud.webp', 'f8b32d9c9a9e9c0955d426dba9becf16dca41d2d629656a6767e56ccd00c2eb9');
  RetireFile('preview\public\week-sun.webp', '9fd6aac52464055bc86cb35da07b274781d57770ca80eafb876e1ccea456f573');
  RetireFile('preview\src\rates.json', '5d5bd2bc84dff9bbe6b70a4d5b663c07f2cd3835bb0431576a2c1e55eeef9508');
  RetireFile('preview\src\rates.json', 'b7f07050f01b54e23d7d85c8375f95ef54f9c6c2bf94ae33d88617797299e47e');
  RetireFile('preview\usage_stream.py', '091cb538e10e5ca839604257bc5d77d68575e1ca710203ddcc2ee3f6b2691754');
  RetireFile('pyexpat.pyd', '0ad63a6ded372577d97a02dfa5b341b5776293e7b20630b80266aec9a8524785');
  RetireFile('python3.dll', '597cc05b287b40c11f21c43abe539ca42ad523a293fbef46368a5801dbf66a26');
  RetireFile('python312.dll', '621af87a2f7c676e5b4a2ce425f48e6d285c7f768aa58fa050ae722225fdbe43');
  RetireFile('pythonnet\runtime\Python.Runtime.deps.json', '1df8757c717cda3d84ba1059d6c0c8d728a64013afcb2564f0edb5fe4582053f');
  RetireFile('pythonnet\runtime\Python.Runtime.dll', '2ebd4492e28442ef1f1af587afe5b3a090c2ebfa220758ded4f1450f2a27f13a');
  RetireFile('pythonnet\runtime\Python.Runtime.xml', 'e4f896b8c692f79c55a766c4269c74d0bb2149a7fcef327c4eaf9faff8d28677');
  RetireFile('select.pyd', '1ed7b94f586922e1b8c2b331b988f82df9fdaa04771e4effec86e7abc349635b');
  RetireFile('setuptools\_vendor\jaraco\text\Lorem ipsum.txt', '37fedcffbf73c4eb9f058f47677cb33203a436ff9390e4d38a8e01c9dad28e0b');
  RetireFile('sqlite3.dll', '610bf50c95d5207943152e776132fc783452387ec1960b8bc7c578a7d1e841a1');
  RetireFile('ucrtbase.dll', '3239227d27667ba20d10a880751924e5719de0078f9fce232d149d383f7681f6');
  RetireFile('unicodedata.pyd', '973ec945b5bc0fcf29d2ad3513c608fd82f99209b7b679a304d3f458b9b4f757');
  RetireFile('webview2\LICENSE.txt', '0af8f1b807512aae39c2ac1aa4d0cae65cabecb6fd554b8439a5162a0d6eca55');
  RetireFile('webview2\Microsoft.Web.WebView2.Core.dll', '43319abb99f77a74cc7e05c987e8e3dc9029bfd95bb2bbb9eef61c4976998313');
  RetireFile('webview2\Microsoft.Web.WebView2.WinForms.dll', 'ad7fa76950f997368c17e8cc83cbaa2e75f8f9b4e66ad793ced7db82cb66caec');
  RetireFile('webview2\NOTICE.txt', '106423785c5b7eba0a8e61d1837f2132e9c828e20ad530f565d981c1df60dd90');
  RetireFile('webview2\WebView2Loader.dll', '37996d81f0f3a13e93549f74f722fce25d70b00e93e4a470c34b75d7231bfd1d');
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  InstalledVersion: String;
begin
  if CurStep = ssInstall then begin
    RetirePreviousRuntime := ExistingInstallation
      and GetVersionNumbersString(ExpandConstant('{app}\CodexDetective.exe'), InstalledVersion)
      and ((InstalledVersion = '0.2.31.0') or (InstalledVersion = '0.2.32.0')
        or (InstalledVersion = '0.2.33.0') or (InstalledVersion = '0.2.34.0')
        or (InstalledVersion = '0.2.35.0'));
  end;
  if (CurStep = ssDone) and RetirePreviousRuntime then
    RetireKnownFiles;
end;
