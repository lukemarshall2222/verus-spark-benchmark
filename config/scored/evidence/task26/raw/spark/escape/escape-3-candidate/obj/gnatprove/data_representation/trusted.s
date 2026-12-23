	.arch armv8-a
	.file	"trusted.ads"
	.text
	.align	3
	.type	trusted__false_claim___wrapped_statements.0, %function
trusted__false_claim___wrapped_statements.0:
.LFB2:
	.cfi_startproc
	stp	x29, x30, [sp, -32]!
	.cfi_def_cfa_offset 32
	.cfi_offset 29, -32
	.cfi_offset 30, -24
	mov	x29, sp
	str	x18, [sp, 24]
	bl	false_claim
	ldp	x29, x30, [sp], 32
	.cfi_restore 30
	.cfi_restore 29
	.cfi_def_cfa_offset 0
	ret
	.cfi_endproc
.LFE2:
	.size	trusted__false_claim___wrapped_statements.0, .-trusted__false_claim___wrapped_statements.0
	.section	.rodata
	.align	3
.LC1:
	.ascii	"failed postcondition from trusted.ads:2"
	.text
	.align	3
	.global	trusted__false_claim
	.type	trusted__false_claim, %function
trusted__false_claim:
.LFB1:
	.cfi_startproc
	stp	x29, x30, [sp, -48]!
	.cfi_def_cfa_offset 48
	.cfi_offset 29, -48
	.cfi_offset 30, -40
	mov	x29, sp
	stp	x20, x21, [sp, 16]
	.cfi_offset 20, -32
	.cfi_offset 21, -24
	add	x0, sp, 48
	str	x0, [sp, 40]
	add	x0, sp, 40
	mov	x18, x0
	bl	trusted__false_claim___wrapped_statements.0
	adrp	x0, .LC1
	add	x20, x0, :lo12:.LC1
	adrp	x0, .LC0
	add	x21, x0, :lo12:.LC0
	mov	x0, x20
	mov	x1, x21
	bl	system__assertions__raise_assert_failure
	.cfi_endproc
.LFE1:
	.size	trusted__false_claim, .-trusted__false_claim
	.section	.rodata
	.align	3
.LC0:
	.word	1
	.word	39
	.text
	.global	trusted_E
	.data
	.align	1
	.type	trusted_E, %object
	.size	trusted_E, 2
trusted_E:
	.zero	2
	.ident	"GCC: (GNAT-FSF-builds) 16.1.0"
	.section	.note.GNU-stack,"",@progbits

	.aeabi_subsection aeabi_feature_and_bits, optional, ULEB128
	.aeabi_attribute Tag_Feature_BTI, 0
	.aeabi_attribute Tag_Feature_PAC, 0
	.aeabi_attribute Tag_Feature_GCS, 0
