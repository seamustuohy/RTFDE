import importlib
import pkgutil
import codecs
from dataclasses import dataclass, field

@dataclass
class BestFitCodec:
    code_page: int
    decode_map: dict[bytes, str]
    encode_map: dict[str, bytes]

    @property
    def name(self) -> str:
        return f"x-bestfit-cp{self.code_page}"

    @property
    def two_byte_prefixes(self) -> frozenset[bytes]:
        return frozenset(key[:1] for key in self.decode_map if len(key) == 2)

    def encode(self, input: str, errors: str = "strict") -> tuple[bytes, int]:
        output = bytearray()

        for position, char in enumerate(input):
            encoded = self.encode_map.get(char)
            if encoded is not None:
                output.extend(encoded)
                continue

            exc = UnicodeEncodeError(
                self.name, input, position, position + 1,
                "character maps to <undefined>",
            )
            replacement, _ = codecs.lookup_error(errors)(exc)

            if not isinstance(replacement, str):
                raise TypeError("encoding error handler must return a string")

            output.extend(self.encode(replacement, errors="strict")[0])

        return bytes(output), len(input)

    def decode(self, input: bytes, errors: str = "strict") -> tuple[str, int]:
        output: list[str] = []
        position = 0

        while position < len(input):
            pair = input[position:position + 2]
            char = self.decode_map.get(pair)

            if char is not None:
                output.append(char)
                position += 2
                continue

            single = input[position:position + 1]
            char = self.decode_map.get(single)

            if char is not None:
                output.append(char)
                position += 1
                continue

            reason = (
                "incomplete multibyte sequence"
                if single in self.two_byte_prefixes and position + 1 == len(input)
                else "illegal multibyte sequence"
            )

            exc = UnicodeDecodeError(
                self.name,
                input,
                position,
                min(position + 2, len(input)),
                reason,
            )
            replacement, new_position = codecs.lookup_error(errors)(exc)

            if not isinstance(replacement, str):
                raise TypeError("decoding error handler must return a string")
            if not position <= new_position <= len(input):
                raise IndexError("decoding error handler returned an invalid position")

            output.append(replacement)
            position = new_position

        return "".join(output), len(input)

def register_bestfit_codec(codec: BestFitCodec) -> str:
    aliases = {
        codec.name.replace("-", "_"),
        f"x_bestfit_cp{codec.code_page}",
    }

    class IncrementalEncoder(codecs.IncrementalEncoder):
        def encode(self, input: str, final: bool = False) -> bytes:
            return codec.encode(input, self.errors)[0]

    class IncrementalDecoder(codecs.BufferedIncrementalDecoder):
        def _buffer_decode(
            self,
            input: bytes,
            errors: str,
            final: bool,
        ) -> tuple[str, int]:
            if not final and input[-1:] in codec.two_byte_prefixes:
                usable = input[:-1]
                return codec.decode(usable, errors)[0], len(usable)

            return codec.decode(input, errors)

    def search(encoding_name: str) -> codecs.CodecInfo | None:
        if encoding_name.replace("-", "_").lower() not in aliases:
            return None

        return codecs.CodecInfo(
            name=codec.name,
            encode=codec.encode,
            decode=codec.decode,
            incrementalencoder=IncrementalEncoder,
            incrementaldecoder=IncrementalDecoder,
        )

    codecs.register(search)
    return codec.name

def register_bestfit_codecs():
    for module_info in pkgutil.iter_modules(__path__):
        module_name = module_info.name

        # Avoid importing private modules if desired
        if module_name.startswith("_"):
            continue

        module = importlib.import_module(f"{__name__}.{module_name}")

        if hasattr(module, "config"):
            cur_codec = BestFitCodec(
                code_page=module.config['code_page'],
                decode_map=module.config['decode_map'],
                encode_map=module.config['encode_map'],
            )
            register_bestfit_codec(cur_codec)


def unregister_bestfit_codecs():
    for module_info in pkgutil.iter_modules(__path__):
        module_name = module_info.name

        # Avoid importing private modules if desired
        if module_name.startswith("_"):
            continue

        module = importlib.import_module(f"{__name__}.{module_name}")

        if hasattr(module, "config"):
            cur_codec = BestFitCodec(
                code_page=module.config['code_page'],
                decode_map=module.config['decode_map'],
                encode_map=module.config['encode_map'],
            )
            register_bestfit_codec(cur_codec)
