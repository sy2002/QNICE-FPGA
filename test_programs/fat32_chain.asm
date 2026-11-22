;
; FAT32 cluster chain regression test: runtime of the testbeds.
; Run with fat32_chain.py, which generates one testbed per case: a list of
; calls of the routines below, followed by an include of this file.
; Every routine takes its parameters from the P_* variables, prints one tagged
; result line and returns. Violations of the calling convention (registers
; that need to be preserved, stack pointer) are counted in V_REGBAD.
;
; For MiSTer2MEGA65 and its ports of work by the MiSTer development team.
; QNICE-FPGA test, 2026, licensed under GPL v3.
;

; print R8 as " hhhh" (keeps nothing)
OUTHEX          INCRB
                MOVE    R8, R0
                MOVE    STR_BLANK, R8
                SYSCALL(puts, 1)
                MOVE    R0, R8
                SYSCALL(puthex, 1)
                DECRB
                RET

; mount partition 1: "MNT err"
OP_MOUNT        INCRB
                MOVE    HANDLE_DEV, R8
                MOVE    1, R9
                SYSCALL(f32_mnt_sd, 1)
                MOVE    R9, R0
                MOVE    STR_MNT, R8
                SYSCALL(puts, 1)
                MOVE    R0, R8
                RSUB    OUTHEX, 1
                SYSCALL(crlf, 1)
                DECRB
                RET

; change directory to @P_PATH: "CD err regbad"
OP_CD           INCRB
                MOVE    HANDLE_DEV, R8
                MOVE    P_PATH, R9
                MOVE    @R9, R9
                XOR     R10, R10
                MOVE    0x5A5A, R12
                MOVE    SP, R1
                SYSCALL(f32_cd, 1)
                XOR     R2, R2
                CMP     SP, R1
                RBRA    _OPCD_1, Z
                ADD     1, R2
_OPCD_1         CMP     0x5A5A, R12
                RBRA    _OPCD_2, Z
                ADD     2, R2
_OPCD_2         CMP     HANDLE_DEV, R8
                RBRA    _OPCD_3, Z
                ADD     4, R2
_OPCD_3         MOVE    R9, R0
                MOVE    STR_CD, R8
                SYSCALL(puts, 1)
                MOVE    R0, R8
                RSUB    OUTHEX, 1
                MOVE    R2, R8
                RSUB    OUTHEX, 1
                SYSCALL(crlf, 1)
                DECRB
                RET

; open current directory into handle @P_FH: "OD err"
OP_OD           INCRB
                MOVE    HANDLE_DEV, R8
                MOVE    P_FH, R9
                MOVE    @R9, R9
                SYSCALL(f32_od, 1)
                MOVE    R9, R0
                MOVE    STR_OD, R8
                SYSCALL(puts, 1)
                MOVE    R0, R8
                RSUB    OUTHEX, 1
                SYSCALL(crlf, 1)
                DECRB
                RET

; one f32_ld call on handle @P_FH with filter @P_FILT; checks R8/R9/R12/SP
; returns R10/R11 of the call in R10/R11
LD_ONE          INCRB
                MOVE    P_FH, R8
                MOVE    @R8, R8
                MOVE    R8, R2
                MOVE    DIRENTRY, R9
                MOVE    P_FILT, R10
                MOVE    @R10, R10
                MOVE    0x5A5A, R12
                MOVE    SP, R1
                SYSCALL(f32_ld, 1)
                CMP     SP, R1
                RBRA    _LDO_BAD, !Z
                CMP     R8, R2
                RBRA    _LDO_BAD, !Z
                CMP     DIRENTRY, R9
                RBRA    _LDO_BAD, !Z
                CMP     0x5A5A, R12
                RBRA    _LDO_BAD, !Z
                RBRA    _LDO_RET, 1
_LDO_BAD        MOVE    V_REGBAD, R3
                ADD     1, @R3
_LDO_RET        DECRB
                RET

; list handle @P_FH until the end or an error, then @P_EXTRA more calls
; "E attr sizehi sizelo name" per entry, "LEND r10 r11 count", "LX r10 r11"
; per extra call, "LREG regbad"
OP_LIST         INCRB
                MOVE    V_REGBAD, R0
                MOVE    0, @R0
                XOR     R6, R6                  ; R6: entry counter
                MOVE    SP, R7                  ; R7: SP at start
_OPL_LOOP       RSUB    LD_ONE, 1
                MOVE    R10, R4
                MOVE    R11, R5
                CMP     0, R5
                RBRA    _OPL_END, !Z
                CMP     1, R4
                RBRA    _OPL_END, !Z
                MOVE    STR_E, R8
                SYSCALL(puts, 1)
                MOVE    DIRENTRY, R8
                ADD     FAT32$DE_ATTRIB, R8
                MOVE    @R8, R8
                RSUB    OUTHEX, 1
                MOVE    DIRENTRY, R8
                ADD     FAT32$DE_SIZE_HI, R8
                MOVE    @R8, R8
                RSUB    OUTHEX, 1
                MOVE    DIRENTRY, R8
                ADD     FAT32$DE_SIZE_LO, R8
                MOVE    @R8, R8
                RSUB    OUTHEX, 1
                MOVE    STR_BLANK, R8
                SYSCALL(puts, 1)
                MOVE    DIRENTRY, R8
                SYSCALL(puts, 1)
                SYSCALL(crlf, 1)
                ADD     1, R6
                CMP     0x7000, R6              ; runaway guard
                RBRA    _OPL_LOOP, !Z
_OPL_END        MOVE    STR_LEND, R8
                SYSCALL(puts, 1)
                MOVE    R4, R8
                RSUB    OUTHEX, 1
                MOVE    R5, R8
                RSUB    OUTHEX, 1
                MOVE    R6, R8
                RSUB    OUTHEX, 1
                SYSCALL(crlf, 1)
                MOVE    P_EXTRA, R6
                MOVE    @R6, R6
_OPL_XL         CMP     0, R6
                RBRA    _OPL_XE, Z
                RSUB    LD_ONE, 1
                MOVE    R10, R4
                MOVE    R11, R5
                MOVE    STR_LX, R8
                SYSCALL(puts, 1)
                MOVE    R4, R8
                RSUB    OUTHEX, 1
                MOVE    R5, R8
                RSUB    OUTHEX, 1
                SYSCALL(crlf, 1)
                SUB     1, R6
                RBRA    _OPL_XL, 1
_OPL_XE         CMP     SP, R7
                RBRA    _OPL_XS, Z
                MOVE    V_REGBAD, R0
                ADD     1, @R0
_OPL_XS         MOVE    STR_LREG, R8
                SYSCALL(puts, 1)
                MOVE    V_REGBAD, R8
                MOVE    @R8, R8
                RSUB    OUTHEX, 1
                SYSCALL(crlf, 1)
                DECRB
                RET

; open file @P_PATH into handle @P_FH: "FO err regbad"
OP_FOPEN        INCRB
                MOVE    HANDLE_DEV, R8
                MOVE    P_FH, R9
                MOVE    @R9, R9
                MOVE    R9, R2
                MOVE    P_PATH, R10
                MOVE    @R10, R10
                XOR     R11, R11
                MOVE    0x5A5A, R12
                MOVE    SP, R1
                SYSCALL(f32_fopen, 1)
                XOR     R3, R3
                CMP     SP, R1
                RBRA    _OPFO_1, Z
                ADD     1, R3
_OPFO_1         CMP     0x5A5A, R12
                RBRA    _OPFO_2, Z
                ADD     2, R3
_OPFO_2         CMP     R9, R2
                RBRA    _OPFO_3, Z
                ADD     4, R3
_OPFO_3         MOVE    R10, R0
                MOVE    STR_FO, R8
                SYSCALL(puts, 1)
                MOVE    R0, R8
                RSUB    OUTHEX, 1
                MOVE    R3, R8
                RSUB    OUTHEX, 1
                SYSCALL(crlf, 1)
                DECRB
                RET

; read handle @P_FH until EOF/error or @P_NHI|@P_NLO bytes
; "FR cnthi cntlo status s1 s2 regbad" (Fletcher-like sums mod 2^16)
OP_FREAD        INCRB
                MOVE    V_REGBAD, R0
                MOVE    0, @R0
                XOR     R0, R0                  ; R0: count lo
                XOR     R1, R1                  ; R1: count hi
                XOR     R2, R2                  ; R2: s1
                XOR     R3, R3                  ; R3: s2
                XOR     R4, R4                  ; R4: status
_OPFR_LOOP      MOVE    P_NLO, R8
                CMP     @R8, R0
                RBRA    _OPFR_GO, !Z
                MOVE    P_NHI, R8
                CMP     @R8, R1
                RBRA    _OPFR_GO, !Z
                RBRA    _OPFR_END, 1
_OPFR_GO        MOVE    P_FH, R8
                MOVE    @R8, R8
                MOVE    R8, R6
                MOVE    0x1111, R11
                MOVE    0x5A5A, R12
                MOVE    SP, R7
                SYSCALL(f32_fread, 1)
                CMP     SP, R7
                RBRA    _OPFR_BAD, !Z
                CMP     R8, R6
                RBRA    _OPFR_BAD, !Z
                CMP     0x1111, R11
                RBRA    _OPFR_BAD, !Z
                CMP     0x5A5A, R12
                RBRA    _OPFR_BAD, !Z
                RBRA    _OPFR_CHK, 1
_OPFR_BAD       MOVE    V_REGBAD, R5
                ADD     1, @R5
_OPFR_CHK       MOVE    R10, R4
                CMP     0, R4
                RBRA    _OPFR_END, !Z
                ADD     R9, R2
                ADD     R2, R3
                ADD     1, R0
                ADDC    0, R1
                RBRA    _OPFR_LOOP, 1
_OPFR_END       MOVE    R0, R5
                MOVE    STR_FR, R8
                SYSCALL(puts, 1)
                MOVE    R1, R8
                RSUB    OUTHEX, 1
                MOVE    R5, R8
                RSUB    OUTHEX, 1
                MOVE    R4, R8
                RSUB    OUTHEX, 1
                MOVE    R2, R8
                RSUB    OUTHEX, 1
                MOVE    R3, R8
                RSUB    OUTHEX, 1
                MOVE    V_REGBAD, R8
                MOVE    @R8, R8
                RSUB    OUTHEX, 1
                SYSCALL(crlf, 1)
                DECRB
                RET

; write @P_NHI|@P_NLO bytes to handle @P_FH, byte = seed + i * step (mod 256)
; "FW cnthi cntlo status regbad"
OP_FWRITE       INCRB
                MOVE    V_REGBAD, R0
                MOVE    0, @R0
                XOR     R0, R0                  ; count lo
                XOR     R1, R1                  ; count hi
                MOVE    P_SEED, R2
                MOVE    @R2, R2                 ; R2: current byte
                XOR     R4, R4                  ; status
_OPFW_LOOP      MOVE    P_NLO, R8
                CMP     @R8, R0
                RBRA    _OPFW_GO, !Z
                MOVE    P_NHI, R8
                CMP     @R8, R1
                RBRA    _OPFW_GO, !Z
                RBRA    _OPFW_END, 1
_OPFW_GO        MOVE    P_FH, R8
                MOVE    @R8, R8
                MOVE    R8, R6
                MOVE    R2, R9
                AND     0x00FF, R9
                MOVE    0x2222, R10
                MOVE    0x1111, R11
                MOVE    0x5A5A, R12
                MOVE    SP, R7
                SYSCALL(f32_fwrite, 1)
                CMP     SP, R7
                RBRA    _OPFW_BAD, !Z
                CMP     R8, R6
                RBRA    _OPFW_BAD, !Z
                CMP     0x2222, R10
                RBRA    _OPFW_BAD, !Z
                CMP     0x1111, R11
                RBRA    _OPFW_BAD, !Z
                CMP     0x5A5A, R12
                RBRA    _OPFW_BAD, !Z
                RBRA    _OPFW_CHK, 1
_OPFW_BAD       MOVE    V_REGBAD, R5
                ADD     1, @R5
_OPFW_CHK       MOVE    R9, R4
                CMP     0, R4
                RBRA    _OPFW_END, !Z
                MOVE    P_STEP, R5
                ADD     @R5, R2
                ADD     1, R0
                ADDC    0, R1
                RBRA    _OPFW_LOOP, 1
_OPFW_END       MOVE    R0, R5
                MOVE    STR_FW, R8
                SYSCALL(puts, 1)
                MOVE    R1, R8
                RSUB    OUTHEX, 1
                MOVE    R5, R8
                RSUB    OUTHEX, 1
                MOVE    R4, R8
                RSUB    OUTHEX, 1
                MOVE    V_REGBAD, R8
                MOVE    @R8, R8
                RSUB    OUTHEX, 1
                SYSCALL(crlf, 1)
                DECRB
                RET

; seek handle @P_FH to @P_NHI|@P_NLO: "FS err regbad"
OP_FSEEK        INCRB
                MOVE    P_FH, R8
                MOVE    @R8, R8
                MOVE    R8, R2
                MOVE    P_NLO, R9
                MOVE    @R9, R9
                MOVE    P_NHI, R10
                MOVE    @R10, R10
                MOVE    R10, R4
                MOVE    0x1111, R11
                MOVE    SP, R1
                SYSCALL(f32_fseek, 1)
                XOR     R3, R3
                CMP     SP, R1
                RBRA    _OPFS_1, Z
                ADD     1, R3
_OPFS_1         CMP     R8, R2
                RBRA    _OPFS_2, Z
                ADD     1, R3
_OPFS_2         CMP     R10, R4
                RBRA    _OPFS_3, Z
                ADD     1, R3
_OPFS_3         CMP     0x1111, R11
                RBRA    _OPFS_4, Z
                ADD     1, R3
_OPFS_4         MOVE    R9, R0
                MOVE    STR_FS, R8
                SYSCALL(puts, 1)
                MOVE    R0, R8
                RSUB    OUTHEX, 1
                MOVE    R3, R8
                RSUB    OUTHEX, 1
                SYSCALL(crlf, 1)
                DECRB
                RET

; close handle @P_FH: "FC err"
OP_FCLOSE       INCRB
                MOVE    P_FH, R8
                MOVE    @R8, R8
                SYSCALL(f32_fclose, 1)
                MOVE    R9, R0
                MOVE    STR_FC, R8
                SYSCALL(puts, 1)
                MOVE    R0, R8
                RSUB    OUTHEX, 1
                SYSCALL(crlf, 1)
                DECRB
                RET

; dump handle @P_FH: "FDH clhi cllo sec idx acchi acclo flags owner"
; owner: 1 = this handle owns the sector buffer, 0 = nobody, 2 = another one
OP_FDH          INCRB
                MOVE    STR_FDH, R8
                SYSCALL(puts, 1)
                MOVE    P_FH, R0
                MOVE    @R0, R0
                MOVE    R0, R8
                ADD     FAT32$FDH_CLUSTER_HI, R8
                MOVE    @R8, R8
                RSUB    OUTHEX, 1
                MOVE    R0, R8
                ADD     FAT32$FDH_CLUSTER_LO, R8
                MOVE    @R8, R8
                RSUB    OUTHEX, 1
                MOVE    R0, R8
                ADD     FAT32$FDH_SECTOR, R8
                MOVE    @R8, R8
                RSUB    OUTHEX, 1
                MOVE    R0, R8
                ADD     FAT32$FDH_INDEX, R8
                MOVE    @R8, R8
                RSUB    OUTHEX, 1
                MOVE    R0, R8
                ADD     FAT32$FDH_ACCESS_HI, R8
                MOVE    @R8, R8
                RSUB    OUTHEX, 1
                MOVE    R0, R8
                ADD     FAT32$FDH_ACCESS_LO, R8
                MOVE    @R8, R8
                RSUB    OUTHEX, 1
                MOVE    R0, R8
                ADD     FAT32$FDH_FLAGS, R8
                MOVE    @R8, R8
                RSUB    OUTHEX, 1
                MOVE    HANDLE_DEV, R1
                ADD     FAT32$DEV_BUFFERED_FDH, R1
                MOVE    @R1, R1
                XOR     R8, R8
                CMP     0, R1
                RBRA    _OPFDH_P, Z
                MOVE    1, R8
                CMP     R1, R0
                RBRA    _OPFDH_P, Z
                MOVE    2, R8
_OPFDH_P        RSUB    OUTHEX, 1
                SYSCALL(crlf, 1)
                DECRB
                RET

; ----------------------------------------------------------------------------
; Variables and strings of the runtime
; ----------------------------------------------------------------------------

P_PATH          .BLOCK  1
P_FH            .BLOCK  1
P_FILT          .BLOCK  1
P_EXTRA         .BLOCK  1
P_NLO           .BLOCK  1
P_NHI           .BLOCK  1
P_STEP          .BLOCK  1
P_SEED          .BLOCK  1
V_REGBAD        .BLOCK  1

HANDLE_DEV      .BLOCK  FAT32$DEV_STRUCT_SIZE
FH0             .BLOCK  FAT32$FDH_STRUCT_SIZE
FH1             .BLOCK  FAT32$FDH_STRUCT_SIZE
FH2             .BLOCK  FAT32$FDH_STRUCT_SIZE
FH3             .BLOCK  FAT32$FDH_STRUCT_SIZE
DIRENTRY        .BLOCK  FAT32$DE_STRUCT_SIZE

STR_BLANK       .ASCII_W " "
STR_MNT         .ASCII_W "MNT"
STR_CD          .ASCII_W "CD"
STR_OD          .ASCII_W "OD"
STR_E           .ASCII_W "E"
STR_LEND        .ASCII_W "LEND"
STR_LX          .ASCII_W "LX"
STR_LREG        .ASCII_W "LREG"
STR_FO          .ASCII_W "FO"
STR_FR          .ASCII_W "FR"
STR_FW          .ASCII_W "FW"
STR_FS          .ASCII_W "FS"
STR_FC          .ASCII_W "FC"
STR_FDH         .ASCII_W "FDH"
STR_DONE        .ASCII_W "DONE\n"
