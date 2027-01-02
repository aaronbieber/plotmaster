"""A stand-in DrawCore board for --fake runs: patches pyserial so that no port is ever opened."""


def install(serial_class, sent):
    """Make `serial_class` answer like the board. `sent` is called with every block of bytes written."""
    q = []

    def write(self, d):
        sent(d)
        for c in d.split(b'\r'):
            if not c:
                continue
            if c in (b'v', b'V'):
                q.append(b'DrawCore V2.09.20230318 \r\n')
                c == b'V' and q.append(b'ok\r\n')
            elif c == b'?':
                q.append(b'<Idle|WPos:0.000,0.000,0.000>\r\n')
            elif c == b'$B':
                q.extend([b'0\r\n', b'ok\r\n'])
            else:
                q.append(b'ok\r\n')
        return len(d)

    R = serial_class
    R.open = lambda self: setattr(self, 'is_open', True)
    R.write = write
    R.readline = lambda self, *x: q.pop(0) if q else b''
    R.timeout = property(lambda self: 1, lambda self, v: None)
    R.flush = lambda self: None
    R.in_waiting = property(lambda self: 0)
    R.close = lambda self: setattr(self, 'is_open', False)
    R.reset_input_buffer = lambda self: q.clear()
    R.read_all = lambda self: b''
