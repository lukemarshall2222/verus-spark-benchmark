	.arch armv8-a
	.file	"main.adb"
	.text
	.section	.rodata
	.align	3
.LC1:
	.ascii	"main.adb:5"
	.text
	.align	3
	.global	_ada_main
	.type	_ada_main, %function
_ada_main:
.LFB1:
	.cfi_startproc
	stp	x29, x30, [sp, -32]!
	.cfi_def_cfa_offset 32
	.cfi_offset 29, -32
	.cfi_offset 30, -24
	mov	x29, sp
	stp	x20, x21, [sp, 16]
	.cfi_offset 20, -16
	.cfi_offset 21, -8
	bl	trusted__false_claim
	adrp	x0, .LC1
	add	x20, x0, :lo12:.LC1
	adrp	x0, .LC0
	add	x21, x0, :lo12:.LC0
	mov	x0, x20
	mov	x1, x21
	bl	system__assertions__raise_assert_failure
	.cfi_endproc
.LFE1:
	.size	_ada_main, .-_ada_main
	.section	.rodata
	.align	3
.LC0:
	.word	1
	.word	10
	.text
	.ident	"GCC: (GNAT-FSF-builds) 16.1.0"
	.section	.note.GNU-stack,"",@progbits

	.aeabi_subsection aeabi_feature_and_bits, optional, ULEB128
	.aeabi_attribute Tag_Feature_BTI, 0
	.aeabi_attribute Tag_Feature_PAC, 0
	.aeabi_attribute Tag_Feature_GCS, 0
