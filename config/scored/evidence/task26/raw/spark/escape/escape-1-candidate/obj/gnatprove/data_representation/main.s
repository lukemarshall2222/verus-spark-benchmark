	.arch armv8-a
	.file	"main.adb"
	.text
	.section	.rodata
	.align	3
.LC1:
	.ascii	"main.adb:3"
	.text
	.align	3
	.global	_ada_main
	.type	_ada_main, %function
_ada_main:
.LFB1:
	.cfi_startproc
	stp	x29, x30, [sp, -16]!
	.cfi_def_cfa_offset 16
	.cfi_offset 29, -16
	.cfi_offset 30, -8
	mov	x29, sp
	adrp	x2, .LC1
	add	x0, x2, :lo12:.LC1
	adrp	x2, .LC0
	add	x1, x2, :lo12:.LC0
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
